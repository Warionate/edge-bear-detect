#!/usr/bin/env python3
"""
Kakip の推論の電力を、NPU（DRP-AI3）と CPU で測る（Jetson 上で実行）。
モデルは SSD MobileNet V2（COCO、300×300）、画像は bear.jpg（960×720）。

1 試行で次を順に行う（各条件の前に base 秒のアイドルを測る）:
  npu_drp : DRP の前処理 ＋ NPU（ssd_bench drp）
  npu_ocv : OpenCV の前処理（CPU）＋ NPU（ssd_bench -）
  cpu_full: 縮小 ＋ 推論（ai-edge-litert、CPU 4 スレッド）
  cpu_inv : 推論だけ（同上）

集計: 実行の最初 skip 秒（モデルの読み込み）と最後 1 秒を除いた平均電力 × 1 回の時間。
「差」は直前のアイドルとの差で計算する。

例:
  python3 kakip_infer_power.py --out results/kakip-infer-20261109 --trials 5
  python3 kakip_infer_power.py --analyze results/kakip-infer-20261109
"""
import argparse
import csv
import json
import os
import re
import signal
import statistics as st
import subprocess
import time

HERE = os.path.dirname(os.path.abspath(__file__))
HOST = "ubuntu@192.168.10.54"
SERIAL = "080480"
SKIP_S = 8.0

CPU_LOOP = r'''
import json, sys, time
import numpy as np
from PIL import Image
from ai_edge_litert.interpreter import Interpreter
mode, seconds, threads = sys.argv[1], float(sys.argv[2]), int(sys.argv[3])
it = Interpreter("ssd_mobilenet_v2_coco_quant_postprocess.tflite", num_threads=threads)
it.allocate_tensors()
inp = it.get_input_details()[0]
h, w = inp["shape"][1:3]
img = Image.open("bear.jpg").convert("RGB")
img.load()
x = np.expand_dims(np.asarray(img.resize((w, h))), 0)
def run():
    if mode == "full":
        y = np.expand_dims(np.asarray(img.resize((w, h))), 0)
    else:
        y = x
    it.set_tensor(inp["index"], y)
    it.invoke()
run()
ts = []
end = time.perf_counter() + seconds
while time.perf_counter() < end:
    a = time.perf_counter()
    run()
    ts.append(time.perf_counter() - a)
print(json.dumps(dict(n=len(ts), mean_ms=1000 * sum(ts) / len(ts), median_ms=1000 * sorted(ts)[len(ts) // 2])))
'''

ENV = "cd ~/bear; export LD_LIBRARY_PATH=/usr/lib/aarch64-linux-gnu/renesas:$LD_LIBRARY_PATH; "
BACKENDS = {
    "npu_drp": ENV + "./npu_bench/build/ssd_bench ssd_mnv2_drpai_v4 bear.jpg drp 1400 2",
    "npu_ocv": ENV + "./npu_bench/build/ssd_bench ssd_mnv2_drpai_v4 bear.jpg - 800 2",
    "cpu_full": ENV + "~/bear-venv/bin/python kakip_power_loop.py full 60 4",
    "cpu_inv": ENV + "~/bear-venv/bin/python kakip_power_loop.py invoke 60 4",
}


def ssh(cmd, timeout=240, input_text=None, retries=4):
    """接続の失敗（戻り値 255）は Wi-Fi の一時的な切れとして、少し待って再試行する"""
    r = None
    for attempt in range(retries):
        r = subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", HOST, cmd],
                           capture_output=True, text=True, timeout=timeout, input=input_text)
        if r.returncode != 255:
            return r
        print(f"ssh 接続失敗（{attempt + 1}/{retries}）: {r.stderr.strip()}", flush=True)
        time.sleep(10)
    return r


def run(args):
    os.makedirs(args.out, exist_ok=True)
    r = ssh("cat > ~/bear/kakip_power_loop.py", input_text=CPU_LOOP)
    if r.returncode != 0:
        raise RuntimeError(r.stderr)

    marks = []
    outputs = {}

    def mark(name):
        marks.append((time.time(), name))
        with open(os.path.join(args.out, "mark.txt"), "a") as f:
            f.write(f"{marks[-1][0]:.3f},{name}\n")
        print(time.strftime("%H:%M:%S"), name, flush=True)

    log = subprocess.Popen(["python3", os.path.normpath(os.path.join(HERE, "..", "common", "km_log.py")), "--serial", SERIAL, "--rate", "50",
                            "--out", os.path.join(args.out, "raw.csv")])
    try:
        time.sleep(5)
        for k in range(args.trials):
            for name, cmd in BACKENDS.items():
                t0 = ssh("cat /sys/class/thermal/thermal_zone0/temp").stdout.strip()
                mark(f"{name}.{k}.base_start temp={t0}")
                time.sleep(args.base)
                mark(f"{name}.{k}.base_end")
                mark(f"{name}.{k}.run_start")
                r = ssh(cmd)
                mark(f"{name}.{k}.run_end")
                if r.returncode != 0:
                    raise RuntimeError(f"{name} 失敗: {r.stderr[-400:]}")
                outputs[f"{name}.{k}"] = r.stdout
                with open(os.path.join(args.out, "outputs.json"), "w") as f:
                    json.dump(outputs, f, ensure_ascii=False, indent=1)
                time.sleep(args.gap)
    finally:
        log.send_signal(signal.SIGINT)
        log.wait(timeout=10)
    analyze(args.out)


def cycle_ms(name, text):
    if name.startswith("cpu"):
        return json.loads(text.strip().splitlines()[-1])["mean_ms"]
    m = re.search(r"total\s+mean\s+([\d.]+)\s*ms", text)
    return float(m.group(1))


def analyze(d):
    with open(os.path.join(d, "raw.csv")) as f:
        rows = [(float(r["t"]), float(r["p"])) for r in csv.DictReader(f)]
    marks = {}
    with open(os.path.join(d, "mark.txt")) as f:
        for line in f:
            t, name = line.strip().split(",", 1)
            marks[name.split()[0]] = float(t)
    outs = json.load(open(os.path.join(d, "outputs.json")))

    def mean_p(a, b):
        x = [p for t, p in rows if a <= t < b]
        return st.mean(x) if x else float("nan")

    res = {}
    table = []
    for key, text in outs.items():
        name, k = key.split(".")
        base = mean_p(marks[f"{name}.{k}.base_start"], marks[f"{name}.{k}.base_end"])
        p = mean_p(marks[f"{name}.{k}.run_start"] + SKIP_S, marks[f"{name}.{k}.run_end"] - 1)
        ms = cycle_ms(name, text)
        rec = dict(backend=name, trial=int(k), base_w=base, run_w=p, ms=ms,
                   e_mj=p * ms, marginal_mj=(p - base) * ms)
        table.append(rec)
        res.setdefault(name, []).append(rec)

    print(f"{'条件':<10}{'n':>3}{'1回[ms]':>10}{'基準W':>8}{'実行W':>8}{'1回[mJ]':>12}{'差[mJ]':>12}")
    for name, v in res.items():
        def ms_(f):
            return st.mean(x[f] for x in v), (st.stdev(x[f] for x in v) if len(v) > 1 else 0.0)
        a, b, c, e, g = ms_("ms"), ms_("base_w"), ms_("run_w"), ms_("e_mj"), ms_("marginal_mj")
        print(f"{name:<10}{len(v):>3}{a[0]:7.2f}±{a[1]:.2f}{b[0]:8.3f}{c[0]:8.3f}"
              f"{e[0]:8.1f}±{e[1]:.1f}{g[0]:8.1f}±{g[1]:.1f}")
    with open(os.path.join(d, "summary.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(table[0].keys()))
        w.writeheader()
        w.writerows(table)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out")
    ap.add_argument("--analyze")
    ap.add_argument("--trials", type=int, default=5)
    ap.add_argument("--base", type=float, default=30)
    ap.add_argument("--gap", type=float, default=20)
    args = ap.parse_args()
    if args.analyze:
        analyze(args.analyze)
    elif args.out:
        run(args)
    else:
        ap.error("--out か --analyze を指定してください")


if __name__ == "__main__":
    main()
