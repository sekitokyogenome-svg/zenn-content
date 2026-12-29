---
title: "LEFT JOINのNULLで、来ていない顧客のスコアが0点になる — SQLiteで再現とCOALESCEでの直し方"
emoji: "🕳️"
type: "tech"
topics: ["bigquery","sql","sqlite","googleanalytics"]
published: false
publish_queue: true
---

## はじめに

「21日以上来ていなければ30点」というルールで休眠ぎみの顧客に点数をつけたところ、**いちばん長く来ていない人が0点になる**。GA4 のイベントを直近28日で集計し、顧客マスタに `LEFT JOIN` すると起きます。

原因は、`NULL >= 21` が真にならないことです。模擬データ1,000人を SQLite に入れて再現し、直し方と、BigQuery ML に渡したときの別のずれを整理します。**データは乱数で作ったもので、実際の顧客の数字ではありません。** BigQuery では実行していません。

## 結果

契約中の顧客1,000人に、最後の来訪からの日数を0〜59日でばらつかせました。点数は「21日以上来ていない: 30点」「スキップ2回以上: 20点」「解約ページを見た: 20点」の足し算です。

| 最後の来訪 | 人数 | 平均点（補わない） | 0点の人数 | 平均点（`COALESCE`） | 0点の人数 |
|---|---:|---:|---:|---:|---:|
| 20日以内 | 366 | 4.9 | 278 | 4.9 | 278 |
| 21〜28日前 | 122 | 36.2 | 0 | 36.2 | 0 |
| **28日以内の来訪なし** | **512** | **4.1** | **407** | **34.1** | **0** |

補わない場合、29日以上来ていない512人は、20日以内に来た人たちと同じくらいの点数になります。30点以上の人は1人もいません。

エラーは出ず、21〜28日前の人には正しく点がつくので、上位の一覧だけを見ていると気づけません。

## なぜ起きるか

### 来ていない人には、行が無い

```sql
WHERE _TABLE_SUFFIX BETWEEN
      FORMAT_DATE('%Y%m%d', DATE_SUB(CURRENT_DATE('Asia/Tokyo'), INTERVAL 28 DAY))
  AND FORMAT_DATE('%Y%m%d', CURRENT_DATE('Asia/Tokyo'))
```

期間を区切って `GROUP BY user_id` すると、その期間にイベントが無いユーザーは結果に現れません。「0回」という行ができるのではなく、行そのものがありません。結合した時点で、行動側の列はすべて NULL になります。

### NULL の比較は、偽の側に落ちる

`NULL >= 21` は TRUE でも FALSE でもなく NULL です。BigQuery の `IF` は、[条件が FALSE か NULL のときに `else_result` の側へ進みます](https://docs.cloud.google.com/bigquery/docs/reference/standard-sql/conditional_expressions)。

```sql
IF(days_since_last_seen >= 21, 30, 0)   -- days_since_last_seen が NULL なら 0
```

加点方式では、「データが無い」と「問題が無い」が同じ0点になります。

## 直し方

顧客マスタを左に置き、結合した直後に補います（BigQuery 用・未実行）。

```sql
SELECT
  c.user_id,
  -- 集計期間は28日前から。行が無い人は29日以上来ていない
  COALESCE(DATE_DIFF(CURRENT_DATE('Asia/Tokyo'),
                     DATE(b.last_seen_ts, 'Asia/Tokyo'), DAY), 29) AS days_since_last_seen,
  COALESCE(b.active_days_28d, 0) AS active_days_28d,
  COALESCE(b.cancel_view_28d, 0) AS cancel_view_28d
FROM `project.dataset.active_subscribers` AS c
LEFT JOIN `project.dataset.behavior_28d` AS b
  ON b.user_id = c.user_id;
```

- **回数の列は0、経過日数の列は「期間＋1」で補う。** 経過日数を0で補うと「今日来た人」になり、誤りがそのまま残ります
- **スコアの式ではなく、特徴量テーブルで補う。** 式の側で直すと、同じテーブルを使う別の処理に NULL が残ります
- **`FULL OUTER JOIN` にしない。** 契約が終わった人や非会員の行も混ざります

29は「29日以上」を1つの値にまとめたものです。60日と29日を区別したいなら、集計期間を延ばすか、最終来訪日だけを別に持ちます。

## BigQuery ML では、0点ではなく「平均的な人」になる

ルールをやめて `ML.PREDICT` に渡しても、NULL の問題は消えません。形が変わります。

公式ドキュメントでは、数値列の NULL は、学習でも予測でも[その列の平均値に置き換えられます](https://docs.cloud.google.com/bigquery/docs/reference/standard-sql/bigqueryml-syntax-predict)。今回の模擬データで、来訪がある人の `days_since_last_seen` の平均は14.0日でした。平均は学習に使ったデータから計算されるので、学習側にも同じように NULL が残っていれば、29日以上来ていない512人が「14日前に来た人」として扱われる計算です。

## 補う前に、NULL の割合を見る

`user_id` は自前で実装しないと入りません。実装が漏れていると、来ている人も「行が無い人」に見えます。補ってしまうと区別がつかないので、先に割合を見ます（BigQuery 用・未実行）。

```sql
SELECT
  COUNT(*) AS subscribers,
  COUNTIF(b.user_id IS NULL) AS no_behavior_row,
  SAFE_DIVIDE(COUNTIF(b.user_id IS NULL), COUNT(*)) AS no_behavior_ratio
FROM `project.dataset.active_subscribers` AS c
LEFT JOIN `project.dataset.behavior_28d` AS b
  ON b.user_id = c.user_id;
```

割合が急に上がった日があれば、顧客の行動より先に計測の変更を疑います。

:::details 再現に使ったコード（Python 3.13、標準ライブラリのみ）
```python
import random
import sqlite3

random.seed(20261229)

# 契約中の顧客1,000人。最後の来訪からの日数を 0〜59 日で作る
# GA4側の集計は直近28日だけなので、29日以上前の人は行動テーブルに行が無い
con = sqlite3.connect(":memory:")
con.execute("CREATE TABLE commerce(user_id TEXT, skip_count_90d INT)")
con.execute("CREATE TABLE behavior(user_id TEXT, days_since_last_seen INT, cancel_view_28d INT)")
for i in range(1000):
    uid, last_seen = f"u{i:04d}", random.randint(0, 59)
    con.execute("INSERT INTO commerce VALUES (?,?)", (uid, random.choice([0, 0, 0, 1, 2])))
    if last_seen <= 28:
        con.execute("INSERT INTO behavior VALUES (?,?,?)",
                    (uid, last_seen, int(random.random() < 0.05)))

SCORE = """
  SELECT c.user_id, b.days_since_last_seen AS d,
    IIF({d} >= 21, 30, 0) + IIF(c.skip_count_90d >= 2, 20, 0)
    + IIF({v} > 0, 20, 0) AS score
  FROM commerce c LEFT JOIN behavior b ON b.user_id = c.user_id
"""
before = SCORE.format(d="b.days_since_last_seen", v="b.cancel_view_28d")
after = SCORE.format(d="COALESCE(b.days_since_last_seen, 29)",
                     v="COALESCE(b.cancel_view_28d, 0)")
GROUP = """
  SELECT CASE WHEN d IS NULL THEN '3: 28日以内の来訪なし'
              WHEN d >= 21 THEN '2: 21〜28日前' ELSE '1: 20日以内' END AS seg,
         COUNT(*), ROUND(AVG(score), 1), SUM(score = 0), SUM(score >= 30)
  FROM ({q}) GROUP BY seg ORDER BY seg
"""
for name, q in (("修正前", before), ("修正後", after)):
    print(name, "| 人数 | 平均点 | 0点の人数 | 30点以上の人数")
    for r in con.execute(GROUP.format(q=q)):
        print("  ", *r, sep=" | ")

print("来訪がある人の days_since_last_seen の平均:",
      con.execute("SELECT ROUND(AVG(days_since_last_seen), 1) FROM behavior").fetchone()[0])
print("NULL >= 21 の結果:", con.execute("SELECT NULL >= 21").fetchone()[0],
      "/ IIF:", con.execute("SELECT IIF(NULL >= 21, 30, 0)").fetchone()[0])
```
:::

## 確かめていないこと

- BigQuery 上での実行結果（`IF` と `ML.PREDICT` の NULL の扱いは、公式ドキュメントの記述によります）
- 実際の顧客データで、来訪の少なさが解約とどれくらい結びつくか。定期購入は自動で届くので、来ていないだけの人もいます

契約データと組み合わせて予兆の一覧を作る全体の流れは、自サイトの[定期購入ECの解約予兆の記事](https://logical-web.jp/blog/subscription-ec-churn-prediction-ga4-bigquery/)にまとめています。
