# 野生動物検知エッジノードの電力・スリープ復帰・推論評価用コード

山中での野生動物（クマ等）検知に向けた、待機電力・起動/復帰時間・AI 推論電力の測定スクリプト、UNO Q / Kakip 用のスリープ制御コード、シミュレーションスクリプトをまとめたリポジトリです。
大容量の測定生ログ（`results/`）、カメラトラップ画像（`data/`）、量子化モデル本体（`.tflite`）は容量の関係で除いています。

## ディレクトリ構成

```text
.
├── common/                 # KM003C 電力計ロギング・区間集計
│   ├── km_log.py
│   └── km_phases.py
├── pi5/                    # Raspberry Pi 5 の待機・起動・推論電力測定
│   ├── pi_power.py         # 待機・停止・起動・推論の一連測定
│   ├── bear_power.py       # Pi 側で動かす TFLite 推論ノード
│   └── boot_trials.py      # RTC 起床による起動時間の反復測定
├── kakip/                  # Kakip (RZ/V2H) の推論・起動・省電力測定
│   ├── kakip_infer_power.py
│   ├── kakip_boot_ready.py
│   ├── serial_cmd.py
│   ├── target/             # Kakip 実機側の起動通知 (kakip_ready.py / .service)
│   └── cm33/               # 内蔵 Cortex-M33 用 Zephyr アプリ・制御スクリプト
│       ├── app_standby/
│       ├── kakip_cm33_standby.py
│       ├── kakip_cm33_alive.py
│       └── kakip_cm33_try.py
├── unoq/                   # Arduino UNO Q (QRB2210 + STM32U585) 関連
│   ├── unoq_cam_wake.py    # s2idle(vmin) 復帰→USB 再接続→撮影→推論
│   ├── unoq_cam_latency.py # 起きたまま状態の撮影・推論遅れ測定
│   ├── unoq_pir_cam.py     # PIR 反応での撮影・推論
│   ├── unoq_model_bench.py # 419 枚サンプルでの複数モデル比較
│   ├── unoq_ready.py / unoq-ready.service
│   ├── sleep_scripts/      # 検証用起動スクリプト (unoq_mpmtest.sh / _cam.sh / .service)
│   ├── kernel_module/      # vmin 到達用カーネルモジュール (rpmsleep.c)
│   └── stm32/              # STM32U585 用スケッチ (pir_wake_shutdown)
├── eval/                   # 滞在時間・1 日電力収支・LoRa 送信・パネル試算
│   ├── adaptive_sim.py
│   ├── trace_snapshot_japan.py
│   ├── policy_sim.py
│   ├── panel_size.py
│   └── lora_budget.py
└── data/                   # サンプル画像のメタデータのみ
    ├── wcs_seq_sample.csv
    └── seqs/README.md
```

## 動作環境・前提

- 測定用親機：Ubuntu 22.04（Jetson AGX Orin 等）、Python 3、`km003c-rs`
- 電力計：ChargerLAB POWER-Z KM003C
- 対象機器：
  - Raspberry Pi 5（Debian 13、`tflite_runtime`）
  - Kakip（RZ/V2H、Ubuntu、`ai-edge-litert` / DRP-AI3）
  - Arduino UNO Q 4 GB（QRB2210 Debian 13 + STM32U585、`ai-edge-litert` / `arduino-cli`）
- センサ・カメラ：HC-SR501（PIR）、Logitech C270（USB カメラ）

※ スクリプト内の IP アドレス、SSH ユーザ名、KM003C シリアル番号、`kakip/serial_cmd.py` の環境変数 `KAKIP_PW` などは実験環境に合わせて書かれているため、別環境で動かす場合は読み替えてください。

## 主な使い方・メモ

### Pi 5 測定
Pi 5 側に `pi5/bear_power.py` を置き、親機から実行します。

```bash
python3 pi5/pi_power.py --pi <user>@<pi_ip> --jetson-ip <host_ip> --idle 180
```

### Kakip 測定
推論電力測定の実行例：

```bash
python3 kakip/kakip_infer_power.py --out results/kakip-infer --trials 5
```

CM33 側の `kakip/cm33/app_standby/` は Zephyr SDK でビルドし、`kakip/cm33/kakip_cm33_standby.py` から U-Boot 経由で起動します。

### UNO Q（vmin + STM32 Shutdown + PIR 復帰）
1. UNO Q 上で `unoq/kernel_module/` をビルドして `rpmsleep.ko` を作成します。
2. `unoq/stm32/pir_wake_shutdown/pir_wake_shutdown.ino` を `arduino-cli`（`arduino:zephyr:unoq`）で書き込みます。
   - **配線注意**：UNO Q の `JCTL` 5 番（`VOL_UP`）は **1.8 V（絶対最大 2.1 V）** です。3.3 V をそのまま出すと壊れるため、スケッチでは `D7` を `INPUT` と `OUTPUT`（`LOW`）のみで切り替え、`HIGH` を出力しない作りにしています。
3. 復帰・撮影・推論の連続測定は `unoq/sleep_scripts/unoq_mpmtest_cam.sh` と `unoq/unoq_cam_wake.py` で実行します（待機前に USB ハブのカメラポート電源を切って `dwc3` を外し、復帰後に再接続して推論します）。

### モデル比較・シミュレーション
UNO Q 等での 419 枚推論ベンチマーク：

```bash
python3 unoq/unoq_model_bench.py --models <models_dir> --images <seqs640_dir> --out results.csv --threads 4
```

シミュレーション系：

```bash
python3 eval/adaptive_sim.py <snapshot_japan_2023_dp.zip>
python3 eval/lora_budget.py
python3 eval/panel_size.py
```

## 外部データ・モデルの入手先

- カメラトラップ画像（419 枚元データ）：LILA BC（WCS Camera Traps / Idaho Camera Traps、CDLA-Permissive 1.0）。詳細は `data/seqs/README.md` と `data/wcs_seq_sample.csv`。
- 滞在時間・反応頻度データ：Snapshot Japan 2023（Zenodo / GBIF の `snapshot_japan_2023_dp.zip`）。
- モデル（INT8 TFLite）：`ssd_mobilenet_v2_coco_quant_postprocess.tflite`、`ssd_mobilenet_v1_quant.tflite`、`mobilenet_v2_1.0_224_quant.tflite`、`efficientdet_lite0_int8.tflite`、`efficientdet_lite2_int8.tflite`
