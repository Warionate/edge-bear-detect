#!/usr/bin/env python3
"""
km_log.py の raw.csv と mark.txt から、区間ごとの平均電力とエネルギーを出す
mark.txt の「名前_start」と「名前_end」を組にする。
例: python3 km_phases.py results/kakip-try-20261106
"""
import csv
import statistics as st
import sys


def main():
    d = sys.argv[1]
    rows = [(float(r["t"]), float(r["p"])) for r in csv.DictReader(open(f"{d}/raw.csv"))]
    starts = {}
    print(f"{'区間':<16}{'秒':>7}{'平均W':>8}{'SD':>7}{'最小':>7}{'最大':>7}{'J':>9}  メモ")
    for line in open(f"{d}/mark.txt"):
        t, name = line.strip().split(",", 1)
        key, _, note = name.partition(" ")
        if key.endswith("_start"):
            starts[key[:-6]] = (float(t), note)
        elif key.endswith("_end") and key[:-4] in starts:
            t0, note = starts.pop(key[:-4])
            p = [x for tt, x in rows if t0 <= tt < float(t)]
            if not p:
                continue
            dur = float(t) - t0
            print(f"{key[:-4]:<16}{dur:7.1f}{st.mean(p):8.3f}{st.pstdev(p):7.3f}"
                  f"{min(p):7.3f}{max(p):7.3f}{st.mean(p) * dur:9.1f}  {note}")


if __name__ == "__main__":
    main()
