# 反応ごとの連続画像（シーケンス）のサンプル（2026-11-20）

- 一覧：`../wcs_seq_sample.csv`（cls, seq_id, frame, datetime, file）。ファイル名は `{seq_id}_{frame}.jpg`
- boar / deer / hare / empty / bear_thibetanus：WCS Camera Traps（LILA BC、CDLA-permissive 1.0）。東南アジア中心。seq は 3〜10 枚のものから各 20 seq を無作為（seed 1）。bear_thibetanus はツキノワグマの全 10 枚（seq は 1〜数枚）
- bear_idaho：Idaho Camera Traps（LILA BC、CDLA-permissive 1.0）。アメリカクロクマ、3〜9 枚の seq から 20 seq
- 取得元：https://storage.googleapis.com/public-datasets-lila/（wcs-unzipped/、idaho-camera-traps/public/）
- `../seqs640/` は 640×480 に縮めたもの（C270 と同じ解像度、JPEG 品質 90）
