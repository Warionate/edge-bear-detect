#!/usr/bin/env python3
"""
Pi 側（Docker の coral-test コンテナ内）で動かす推論プログラム。
Jetson の pi_power.py に UDP でイベントを知らせ、電力の区間を区切ってもらう。

モード:
  ready : モデルを読み込み、1 回推論して「推論できる状態」になったら READY を送って終了
          （起動時に systemd から呼び、「起動→推論できるまで」を測る）
  loop  : 一定時間、推論を繰り返す。開始と終了を LOOP_START_<what> / LOOP_END_<what> で送る
          --what full   : 画像の縮小＋入力＋推論＋出力の取り出し（実際の処理に近い）
          --what invoke : 縮小済みの入力で推論だけ

時刻は CLOCK_BOOTTIME（起動からの秒数）で記録して一緒に送る。
Jetson 側は「受け取った時刻 −（送った時刻 − イベントの時刻）」でイベントの時刻を直すので、
起動直後でネットワークの準備が遅れて送信が遅れても、時刻はずれない。
"""
import time

def bt():
    return time.clock_gettime(time.CLOCK_BOOTTIME)

T_PROC = bt()  # Python が動き始めた時刻（重い import の前）

import argparse
import json
import os
import socket
import statistics

import numpy as np
from PIL import Image
import tflite_runtime.interpreter as tflite

HERE = os.path.dirname(os.path.abspath(__file__))


def notify(addr, ev, ev_bt, extra=None, wait_total=180):
    """イベントを UDP で送り、ACK が返るまで送り直す"""
    extra = extra or {}
    print(f"[{ev}] boottime={ev_bt:.3f} {extra}", flush=True)
    if not addr:
        return True
    host, port = addr.rsplit(":", 1)
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.settimeout(0.3)
    end = bt() + wait_total
    while bt() < end:
        msg = dict(ev=ev, ev_bt=ev_bt, send_bt=bt(), **extra)
        try:
            s.sendto(json.dumps(msg).encode(), (host, int(port)))
            data, _ = s.recvfrom(256)
            if data.decode() == f"ACK {ev}":
                return True
        except OSError:  # タイムアウト、ネットワーク未準備など
            time.sleep(0.2)
    print(f"[{ev}] ACK が返りませんでした", flush=True)
    return False


def load_labels(path):
    """「番号 ラベル」「番号: ラベル」の形式と、1 行に 1 ラベル（行番号が番号）の形式に対応"""
    labels = {}
    with open(path, encoding="utf-8") as f:
        lines = [l.strip() for l in f if l.strip()]
    for idx, line in enumerate(lines):
        head, _, rest = line.replace(":", " ", 1).partition(" ")
        if head.isdigit() and rest.strip():
            labels[int(head)] = rest.strip()
        else:
            labels[idx] = line
    return labels


def make_interpreter(model, threads, edgetpu):
    if edgetpu:
        it = tflite.Interpreter(
            model_path=model,
            experimental_delegates=[tflite.load_delegate("libedgetpu.so.1")])
    else:
        it = tflite.Interpreter(model_path=model, num_threads=threads)
    it.allocate_tensors()
    return it


class Detector:
    def __init__(self, model, threads, edgetpu):
        self.it = make_interpreter(model, threads, edgetpu)
        inp = self.it.get_input_details()[0]
        self.in_idx = inp["index"]
        _, self.h, self.w, _ = inp["shape"]
        self.outs = [o["index"] for o in self.it.get_output_details()]

    def preprocess(self, img):
        x = img.resize((self.w, self.h), Image.LANCZOS)
        return np.asarray(x, dtype=np.uint8)[np.newaxis]

    def run(self, x):
        self.it.set_tensor(self.in_idx, x)
        self.it.invoke()
        # SSD（後処理込み）の出力：枠、クラス、スコア、個数
        return [self.it.get_tensor(i) for i in self.outs]


def top_detection(outs, labels):
    _, classes, scores, count = outs
    n = int(count[0])
    if n == 0:
        return "なし"
    k = int(np.argmax(scores[0][:n]))
    c = int(classes[0][k])
    return f"{labels.get(c, c)} {float(scores[0][k]):.3f}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["ready", "loop"], required=True)
    ap.add_argument("--what", choices=["full", "invoke"], default="full")
    ap.add_argument("--notify", help="Jetson の IP:ポート（例 192.168.10.50:5005）")
    ap.add_argument("--model", default=os.path.join(
        HERE, "ssd_mobilenet_v2_coco_quant_postprocess.tflite"))
    ap.add_argument("--labels", default=os.path.join(HERE, "coco_labels.txt"))
    ap.add_argument("--image", default=os.path.join(HERE, "bear.jpg"))
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--edgetpu", action="store_true",
                    help="Coral で動かす（モデルは *_edgetpu.tflite を指定）")
    ap.add_argument("--duration", type=float, default=60)
    args = ap.parse_args()

    t_import = bt()
    labels = load_labels(args.labels)
    det = Detector(args.model, args.threads, args.edgetpu)
    t_model = bt()

    # 画像はメモリに読み込んでおく（ファイル読み込みは測らない）
    img = Image.open(args.image).convert("RGB")
    img.load()
    x = det.preprocess(img)
    outs = det.run(x)  # 1 回目（初回は遅い）
    t_ready = bt()
    info = dict(
        proc_bt=T_PROC, import_bt=t_import, model_bt=t_model,
        image=os.path.basename(args.image), image_size=list(img.size),
        backend="edgetpu" if args.edgetpu else f"cpu{args.threads}",
        top=top_detection(outs, labels),
    )

    if args.mode == "ready":
        notify(args.notify, "READY", t_ready, info)
        return

    # loop：少し慣らしてから測る
    for _ in range(5):
        det.run(det.preprocess(img) if args.what == "full" else x)

    times = []
    t0 = bt()
    notify(args.notify, f"LOOP_START_{args.what}", t0, info, wait_total=10)
    t_loop0 = bt()  # 送信にかかった時間は測定区間に入れない
    end = t_loop0 + args.duration
    while True:
        a = time.perf_counter()
        if args.what == "full":
            det.run(det.preprocess(img))
        else:
            det.run(x)
        times.append(time.perf_counter() - a)
        if bt() >= end:
            break
    t1 = bt()
    n = len(times)
    res = dict(
        n=n, loop_s=t1 - t_loop0,
        median_ms=statistics.median(times) * 1000,
        mean_ms=statistics.mean(times) * 1000,
        loop_start_bt=t_loop0,
        **info,
    )
    notify(args.notify, f"LOOP_END_{args.what}", t1, res, wait_total=10)


if __name__ == "__main__":
    main()
