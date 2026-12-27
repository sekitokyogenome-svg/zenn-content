---
title: "計算済みのroas列をAVGすると合計行が2.09から4.93に化ける — SQLiteで再現"
emoji: "🧮"
type: "tech"
topics: ["lookerstudio","sql","sqlite","bigquery"]
published: false
publish_queue: true
---

## はじめに

日ごと・キャンペーンごとに `SAFE_DIVIDE(revenue, cost) AS roas` まで計算したテーブルを BI ツールにつなぎ、`roas` の集計方法を「平均」にすると、合計行の値が実際のROASとずれます。

この記事では、模擬データ90行を SQLite に入れ、集計のしかたで値がどれだけ変わるかを比べます。**データは乱数で作ったもので、実際の広告の成果ではありません。** BigQuery と Data Studio（旧 Looker Studio）の画面では動かしていません。

## 結果

3キャンペーン×30日の費用と売上から、ROASを5通りで計算しました。

| campaign | 費用 | 売上 | `SUM/SUM` | `AVG`（費用0はNULL） | `AVG`（費用0は0） | `SUM(roas)` | 費用で加重 |
|---|---:|---:|---:|---:|---:|---:|---:|
| generic | 882,840 | 1,494,000 | 1.69 | 1.68 | 1.68 | 50.31 | 1.69 |
| remarketing | 90,649 | 330,000 | 3.64 | 3.72 | 2.85 | 85.46 | 3.64 |
| brand | 29,626 | 276,000 | 9.32 | 9.11 | 9.11 | 273.23 | 9.32 |
| **合計** | **1,003,115** | **2,100,000** | **2.09** | **4.93** | **4.54** | **409.0** | **2.09** |

正しいのは `SUM(revenue) / SUM(cost)` の 2.09 です。

### キャンペーン単位では、間違いに気づきにくい

`generic` と `brand` の行は、`AVG` でも `SUM/SUM` に近い値です。同じキャンペーンの中では日ごとの費用が似ているので、単純平均でも大きくはずれません。

ずれが目立つのは、費用の規模が違うものを混ぜた合計行です。費用が全体の約3%しかない `brand` が、約88%を占める `generic` と同じ30行ぶんの重さで数えられます。**キャンペーン別の行だけを検算して「合っている」と判断すると、合計行のずれを見落とします。**

### `ELSE 0` は別のずれを足す

`remarketing` は、費用0の日が7日あります。ゼロ除算を避けるために `ELSE 0` と書くと、その日が「ROAS 0の日」として平均に入り、3.72 が 2.85 に下がりました。NULL なら `AVG` の対象から外れます。

CPA（費用 ÷ 注文数）でも値は下がりますが、CPAは低いほど良い指標なので、実際より良く見えるほうにずれます。

| 計算 | 全体のCPA |
|---|---:|
| `SUM(cost) / SUM(orders)` | 2,866円 |
| `AVG`（注文0はNULL） | 2,345円 |
| `AVG`（注文0は0） | 1,980円 |

このデータには、費用がかかったのに注文が0件の行が7行ありました。`ELSE 0` では、それが「0円で獲得できた行」として混ざり、CPAが良く見えます。NULL にしても正しい値には戻りません。費用の規模が違う行を同じ重さで平均しているのが主な原因で、加えて、注文0件だった7行の費用（計9,864円）も計算から消えます。

## 直し方

### 比率を持たせず、分子と分母を渡す

テーブルには `cost` と `revenue` だけを残し、割り算は表示する側で行います。Data Studio の計算フィールドなら次の式です。

```text
CASE WHEN SUM(cost) > 0 THEN SUM(revenue) / SUM(cost) END
```

[`CASE` は `ELSE` を省くと、どの条件にも合わないときに NULL を返します](https://docs.cloud.google.com/data-studio/case-searched)。

ただし、GA4 や Google 広告に直接つないだデータソースでは、指標が集計済みで届くため、`SUM()` を重ねると [`Re-aggregating metrics is not supported` というエラー](https://docs.cloud.google.com/data-studio/what-does-the-unable-to-aggregate-ratio-metrics-error-mean)になります。上の式は、BigQuery やスプレッドシートの未集計の行を渡す場合のものです。

### 費用で加重すれば戻せるが、条件がある

`roas` 列しか使えない場合でも、`cost` があれば `SUM(roas * cost) / SUM(cost)` で復元できます。表の右端がそれで、2.09 に戻りました。

これは、費用0の行の売上も0だったからです。広告を止めた翌日に売れた注文があると、その行は `roas` が NULL なので売上ごと消え、`SUM/SUM` より低くなります。元の `revenue` が残っているなら、そちらを使うほうが安全です。

## テーブル側で見張る

比率の列を平均していないかは、合計の検算で見つけられます。BIの画面の合計行と、次の値を見比べます（BigQuery 用・未実行）。

```sql
SELECT
  SAFE_DIVIDE(SUM(revenue), SUM(cost)) AS roas_expected,
  AVG(SAFE_DIVIDE(revenue, cost)) AS roas_if_averaged
FROM `project.dataset.ads_daily`
WHERE date BETWEEN '2026-11-01' AND '2026-11-30';
```

画面の値が `roas_if_averaged` と一致したら、集計方法が「平均」になっています。`ELSE 0` で作った列の場合は、`AVG(IFNULL(SAFE_DIVIDE(revenue, cost), 0))` とも比べます。両者が近い期間では見分けがつかないので、費用の規模が違うキャンペーンを含めて比べてください。

:::details 再現に使ったコード（Python 3.13、標準ライブラリのみ）
```python
import random
import sqlite3

random.seed(20261227)

# (キャンペーン, 1日の平均費用, 真のROAS, 配信がある日の割合)
CAMPAIGNS = [
    ("brand", 1_000, 9.0, 1.0),
    ("generic", 30_000, 1.8, 1.0),
    ("remarketing", 4_000, 4.0, 0.7),
]
AOV = 6_000  # 1注文あたりの平均金額

rows = []
for day in range(1, 31):
    for name, avg_cost, roas, active in CAMPAIGNS:
        cost = round(avg_cost * random.uniform(0.7, 1.3)) if random.random() < active else 0
        # 期待注文数 = 費用 × ROAS ÷ 単価。200回の試行で注文数をばらつかせる
        p = cost * roas / AOV / 200
        orders = sum(random.random() < p for _ in range(200))
        rows.append((f"2026-11-{day:02d}", name, cost, orders, orders * AOV))

con = sqlite3.connect(":memory:")
con.execute("CREATE TABLE ads(date TEXT, campaign TEXT, cost INT, orders INT, revenue INT)")
con.executemany("INSERT INTO ads VALUES (?,?,?,?,?)", rows)

METRICS = """
  SUM(cost), SUM(revenue),
  ROUND(1.0 * SUM(revenue) / NULLIF(SUM(cost), 0), 2),
  ROUND(AVG(1.0 * revenue / NULLIF(cost, 0)), 2),
  ROUND(AVG(CASE WHEN cost > 0 THEN 1.0 * revenue / cost ELSE 0 END), 2),
  ROUND(SUM(1.0 * revenue / NULLIF(cost, 0)), 2),
  ROUND(SUM(1.0 * revenue / NULLIF(cost, 0) * cost) / SUM(cost), 2)
"""
print("campaign | cost | revenue | SUM/SUM | AVG(NULL) | AVG(ELSE 0) | SUM(roas) | 費用で加重")
for r in con.execute(f"SELECT campaign, {METRICS} FROM ads GROUP BY campaign ORDER BY SUM(cost) DESC"):
    print(*r, sep=" | ")
print(*con.execute(f"SELECT '合計', {METRICS} FROM ads").fetchone(), sep=" | ")

n, zero_orders, zero_cost = con.execute(
    "SELECT COUNT(*), SUM(cost > 0 AND orders = 0), SUM(cost = 0) FROM ads").fetchone()
print(f"rows={n} 費用あり注文0={zero_orders} 費用0={zero_cost}")

print("CPA: SUM/SUM | AVG(NULL) | AVG(ELSE 0)")
print(*con.execute("""SELECT ROUND(1.0*SUM(cost)/SUM(orders)),
  ROUND(AVG(1.0*cost/NULLIF(orders,0))),
  ROUND(AVG(CASE WHEN orders>0 THEN 1.0*cost/orders ELSE 0 END)) FROM ads""").fetchone(), sep=" | ")
```
:::

## 確かめていないこと

- Data Studio の画面で、集計方法を変えたときの合計行の表示
- 実際の広告データでのずれの大きさ（上の数字は、費用の差をどう置いたかで変わります）

赤字になるROASの線を粗利率から決める方法は、自サイトの[ROAS・CPAを自動計算する設定](https://logical-web.jp/blog/looker-studio-custom-metrics-roas-cpa/)にまとめています。
