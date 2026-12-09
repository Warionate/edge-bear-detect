#!/usr/bin/env python3
"""UNO Q で複数のモデルを、反応ごとの連続画像（seqs640）に通して、時間と判定を記録する。

使い方（UNO Q の bear-venv で）:
  python unoq_model_bench.py --models DIR --images DIR --out results.csv --threads 4

- モデルごとに、全画像を 1 回ずつ通す。最初の 3 枚は暖機として記録だけして集計から外せるよう warm=1 を付ける
- 1 枚ごとに、縮小（resize）と推論（invoke）の時間を別々に記録する
- モデルの切り替わりの時刻を marks.txt に書く（電力の区間分けに使う）
- 判定：検出モデルは COCO の動物（bird〜giraffe）でスコアが最大のもの、分類モデルは top1 と、クマ・イノシシ・ウサギ類の合計確率
"""
import argparse, csv, glob, os, time

import cv2
import numpy as np
from ai_edge_litert.interpreter import Interpreter

COCO_ANIMALS = {"bird", "cat", "dog", "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe"}
IMNET_GROUPS = {
    "bear": {"brown bear", "American black bear", "ice bear", "sloth bear"},
    "boar": {"hog", "wild boar", "warthog"},
    "hare": {"wood rabbit", "hare", "Angora"},
}


def load_labels(path):
    return [l.strip() for l in open(path)]


def coco_names(models_dir):
    # 0 始まり（0 = person）。UNO Q の ~/bear/coco_labels.txt と同じ並び
    p = os.path.join(models_dir, "coco_labels.txt")
    return load_labels(p)


def prep(img_bgr, inp):
    h, w = inp["shape"][1], inp["shape"][2]
    rgb = cv2.cvtColor(cv2.resize(img_bgr, (w, h)), cv2.COLOR_BGR2RGB)
    if inp["dtype"] == np.uint8:
        x = rgb.astype(np.uint8)
    elif inp["dtype"] == np.int8:
        x = (rgb.astype(np.int16) - 128).astype(np.int8)
    else:
        x = (rgb.astype(np.float32) / 127.5) - 1.0
    return x[None, ...]


def parse_det(it, names):
    outs = [it.get_tensor(o["index"]) for o in it.get_output_details()]
    raw = [o for o in outs if o.ndim == 3 and o.shape[-1] > 4]
    if raw:
        # EfficientDet-Lite（MediaPipe 版）：候補 × 90 クラスの生のスコア。NMS なしで、クラスごとの最大を使う
        s = raw[0][0].astype(np.float32)
        if s.max() > 1.0 or s.min() < 0.0:
            s = 1.0 / (1.0 + np.exp(-s))
        cm = s.max(0)
        t = int(cm.argmax())
        an = [i for i in range(len(cm)) if i < len(names) and names[i] in COCO_ANIMALS]
        a = max(an, key=lambda i: cm[i]) if an else t
        return {"top": names[t] if t < len(names) else str(t), "top_score": round(float(cm[t]), 3),
                "animal": names[a] if cm[a] > 0 else "", "animal_score": round(float(cm[a]), 3)}
    two = [o[0] for o in outs if o.ndim == 2]
    # クラスは全部が整数の値、スコアは 0〜1 の小数
    ints = [t for t in two if np.allclose(t, np.round(t)) and t.max() > 1]
    classes = ints[0] if ints else two[0]
    scores = next(t for t in two if t is not classes)
    a_name, a_sc, t_name, t_sc = "", 0.0, "", 0.0
    for c, s in zip(classes, scores):
        c = int(c)
        n = names[c] if 0 <= c < len(names) else str(c)
        if s > t_sc:
            t_name, t_sc = n, float(s)
        if n in COCO_ANIMALS and s > a_sc:
            a_name, a_sc = n, float(s)
    return {"top": t_name, "top_score": round(t_sc, 3), "animal": a_name, "animal_score": round(a_sc, 3)}


def parse_cls(it, labels):
    o = it.get_output_details()[0]
    v = it.get_tensor(o["index"])[0].astype(np.float32)
    sc, zp = o["quantization"]
    if sc:
        v = (v - zp) * sc
    if v.max() > 1.0 or v.min() < 0:
        e = np.exp(v - v.max()); v = e / e.sum()
    k = int(v.argmax())
    res = {"top": labels[k], "top_score": round(float(v[k]), 3)}
    for g, names in IMNET_GROUPS.items():
        res["p_" + g] = round(float(sum(v[i] for i, l in enumerate(labels) if l in names)), 3)
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", required=True)
    ap.add_argument("--images", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--only", default="", help="カンマ区切りでモデル名を絞る")
    ap.add_argument("--gap", type=float, default=20.0, help="モデルの間に休む秒（電力の区間を分けるため）")
    a = ap.parse_args()

    names = coco_names(a.models)
    imlabels = load_labels(os.path.join(a.models, "imagenet_labels.txt"))
    models = sorted(glob.glob(os.path.join(a.models, "*.tflite")))
    if a.only:
        keep = a.only.split(",")
        models = [m for m in models if any(k in m for k in keep)]
    images = sorted(glob.glob(os.path.join(a.images, "*", "*.jpg")))
    marks = open(os.path.splitext(a.out)[0] + "_marks.txt", "a")
    fields = ["model", "cls", "file", "warm", "t_resize_ms", "t_invoke_ms", "top", "top_score",
              "animal", "animal_score", "p_bear", "p_boar", "p_hare"]
    w = csv.DictWriter(open(a.out, "w", newline=""), fieldnames=fields, extrasaction="ignore")
    w.writeheader()

    for m in models:
        mn = os.path.basename(m)
        it = Interpreter(model_path=m, num_threads=a.threads)
        it.allocate_tensors()
        inp = it.get_input_details()[0]
        is_cls = len(it.get_output_details()) == 1
        print(mn, "input", inp["shape"], inp["dtype"].__name__, "cls" if is_cls else "det", flush=True)
        marks.write(f"{time.time():.3f} start {mn}\n"); marks.flush()
        for n, f in enumerate(images):
            img = cv2.imread(f)
            t0 = time.perf_counter(); x = prep(img, inp)
            t1 = time.perf_counter(); it.set_tensor(inp["index"], x); it.invoke()
            t2 = time.perf_counter()
            r = parse_cls(it, imlabels) if is_cls else parse_det(it, names)
            r.update(model=mn, cls=os.path.basename(os.path.dirname(f)), file=os.path.basename(f),
                     warm=int(n < 3), t_resize_ms=round((t1 - t0) * 1e3, 2), t_invoke_ms=round((t2 - t1) * 1e3, 2))
            w.writerow(r)
        marks.write(f"{time.time():.3f} end {mn}\n"); marks.flush()
        del it
        time.sleep(a.gap)
    print("DONE", flush=True)


if __name__ == "__main__":
    main()
