#!/usr/bin/env python3
"""
Snapshot Japan 2023（Camtrap DP）の observations.csv / deployments.csv から、
日本のカメラ 90 台の反応列を取り出し、クマ（Ursus thibetanus）の滞在時間と時刻、
電力の方式の再生を行う。

データ: https://gbif.jp/ipt/archive.do?r=snapshot_japan_2023 （CC BY 4.0）
論文: Fukasawa et al. 2025, Biodiversity Data Journal 13: e141168
調査の設定: 1 反応あたり 1〜5 枚、反応と反応の間の待ち時間なし（quiet period なし）、
トリガー速度 0.5 s 未満。1 分以内に連続した画像は 1 シーケンス（イベント）にまとめられている。

例:
  python3 -I trace_snapshot_japan.py snapshot_japan_2023_dp.zip --p-idle 2.626 \
      --boot-runs results/boot-wait-online-20261109 --runs results/20261102-031636 ...
"""
import argparse
import collections
import csv
import datetime as dt
import io
import math
import os
import statistics as st
import sys
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import policy_sim  # noqa: E402

BEAR = "Ursus thibetanus"
THS = [1, 5, 10, 15, 19.2, 24.5, 30, 60, 120, 300]
TAU = [0, 60, 300, 1800, 3600, 14400, math.inf]


def parse(ts):
    return dt.datetime.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S")


def load(path):
    z = zipfile.ZipFile(path)

    def read(n):
        return list(csv.DictReader(io.StringIO(z.read(n).decode("utf-8", "replace"))))
    deps = {d["deploymentID"]: d for d in read("deployments.csv")}
    events = {}
    for r in read("observations.csv"):
        if r["observationLevel"] != "event":
            continue
        e = events.setdefault(r["eventID"], dict(dep=r["deploymentID"], t0=parse(r["eventStart"]),
                                                 t1=parse(r["eventEnd"]), types=set(), sp=set()))
        e["types"].add(r["observationType"])
        if r["scientificName"]:
            e["sp"].add(r["scientificName"])
    return deps, list(events.values())


def kind(e):
    if BEAR in e["sp"]:
        return "bear"
    if e["types"] == {"blank"}:
        return "blank"
    if "human" in e["types"]:
        return "human"
    if "vehicle" in e["types"]:
        return "vehicle"
    if "animal" in e["types"]:
        return "animal"
    return "other"


def quant(v, qs=(0.25, 0.5, 0.75, 0.9)):
    s = sorted(v)
    return [s[min(int(len(s) * q), len(s) - 1)] for q in qs]


def shares(dur):
    return " ".join(f"≥{t:g}:{sum(1 for x in dur if x >= t) / len(dur):.2f}" for t in THS)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("zip")
    ap.add_argument("--p-idle", type=float, required=True)
    ap.add_argument("--runs", nargs="+", required=True, help="11/02 の 5 回（停止・推論の値）")
    ap.add_argument("--boot-summary", help="boot_trials.py の summary.csv（無くてもよい）")
    ap.add_argument("--tz-hours", type=float, default=0, help="時刻に足す時間（Z が UTC の場合は 9）")
    args = ap.parse_args()

    deps, events = load(args.zip)
    shift = dt.timedelta(hours=args.tz_hours)
    for e in events:
        e["kind"] = kind(e)
        e["t0_l"] = e["t0"] + shift
    print(f"カメラ {len(deps)} 台、イベント {len(events)} 件: {collections.Counter(e['kind'] for e in events).most_common()}")
    print("cameraDelay:", collections.Counter(d["cameraDelay"] for d in deps.values()).most_common(8))
    print("baitUse:", collections.Counter(d["baitUse"] for d in deps.values()).most_common())

    def hist(k):
        h = collections.Counter(e["t0_l"].hour for e in events if e["kind"] == k)
        return [h.get(i, 0) for i in range(24)]
    for k in ("human", "vehicle", "animal", "bear", "blank"):
        print(f"時刻の分布 {k:8s}:", hist(k))

    # カメラごとの露出と反応
    per = collections.defaultdict(list)
    for e in events:
        per[e["dep"]].append(e)
    info = []
    for d, v in deps.items():
        a, b = parse(v["deploymentStart"]), parse(v["deploymentEnd"])
        days = (b - a).total_seconds() / 86400
        info.append(dict(dep=d, group=v["deploymentGroups"], days=days, start=a, ev=sorted(per[d], key=lambda x: x["t0"])))
    rates = [len(i["ev"]) / i["days"] for i in info if i["days"] > 0]
    q = quant(rates)
    print(f"\n反応/日（カメラごと、{len(rates)} 台）: 平均 {st.mean(rates):.2f}、四分位 {q[0]:.2f}/{q[1]:.2f}/{q[2]:.2f}、90% {q[3]:.2f}、最大 {max(rates):.2f}")
    print(f"露出 合計 {sum(i['days'] for i in info):.0f} カメラ日")
    k = collections.Counter(e["kind"] for e in events)
    print(f"クマ以外の割合 {1 - k['bear'] / sum(k.values()):.4f}、blank の割合 {k['blank'] / sum(k.values()):.3f}")

    # アレイごとのクマ
    g = collections.Counter(i["group"] for i in info for e in i["ev"] if e["kind"] == "bear")
    print("アレイごとのクマのイベント:", g.most_common())

    # 滞在の手がかり（イベントの長さ）
    bear = [e for e in events if e["kind"] == "bear"]
    dur = [(e["t1"] - e["t0"]).total_seconds() for e in bear]
    print(f"\nクマのイベント {len(bear)} 件の長さ [s]: 中央値 {st.median(dur):.0f}、四分位 {quant(dur)}")
    print("  " + shares(dur))
    # 30 分でつないだ塊
    for gap in (60, 300, 1800):
        bouts = []
        by = collections.defaultdict(list)
        for e in bear:
            by[e["dep"]].append(e)
        for v in by.values():
            v.sort(key=lambda x: x["t0"])
            s, t = v[0]["t0"], v[0]["t1"]
            for e in v[1:]:
                if (e["t0"] - t).total_seconds() <= gap:
                    t = max(t, e["t1"])
                else:
                    bouts.append((t - s).total_seconds())
                    s, t = e["t0"], e["t1"]
            bouts.append((t - s).total_seconds())
        print(f"  {gap} s 以内をつなぐ塊 {len(bouts)} 個: 中央値 {st.median(bouts):.0f} s、" + shares(bouts))
    for name, sel in (("大型哺乳類 Sus scrofa", "Sus scrofa"), ("Cervus nippon", "Cervus nippon")):
        x = [(e["t1"] - e["t0"]).total_seconds() for e in events if sel in e["sp"]]
        if x:
            print(f"{name}: {len(x)} 件、中央値 {st.median(x):.0f} s、" + shares(x))

    # 電力の方式の再生
    m = policy_sim.load_measured(args.runs)
    conds = [("起動 24.2 s（11/02 実測）", dict(m))]
    if args.boot_summary:
        with open(args.boot_summary) as f:
            rows = [r for r in csv.DictReader(f) if r["condition"] == "no_wait"]
        conds.append(("起動 19.2 s（wait-online なし、実測）",
                      dict(m, t_boot=st.mean(float(r["ready_s"]) for r in rows),
                           e_boot=st.mean(float(r["ready_j"]) for r in rows))))
    use = [i for i in info if i["days"] >= 30]
    print(f"\n再生に使うカメラ {len(use)} 台（30 日以上）")
    for name, mm in conds:
        print(f"== {name}")
        print(f"{'tau':>8}{'Wh/日(中央値)':>14}{'Wh/日(平均)':>12}{'起動/日':>9}{'クマ起動済':>12}{'反応の平均遅れ':>14}")
        for tau in TAU:
            wh, boots, lat_all, hit, n_b = [], [], [], 0, 0
            for i in use:
                ev = [(e["t0"] - i["start"]).total_seconds() for e in i["ev"]]
                ev2 = [x for x in ev if x >= 0]
                total = i["days"] * 86400
                e, lat, b = policy_sim.simulate(ev2, total, tau, mm, args.p_idle)
                wh.append(e / 3600 / i["days"])
                boots.append(b / i["days"])
                lat_all += lat
                off = len(ev) - len(ev2)
                for x, q2 in zip(lat, i["ev"][off:]):
                    if q2["kind"] == "bear":
                        n_b += 1
                        hit += 1 if x <= 1.0 else 0
            print(f"{tau:8g}{st.median(wh):14.2f}{st.mean(wh):12.2f}{st.mean(boots):9.2f}"
                  f"{(hit / n_b if n_b else float('nan')):12.3f}{(st.mean(lat_all) if lat_all else 0):14.2f}")


if __name__ == "__main__":
    main()
