---
title: "SUM(a - b) と SUM(a) - SUM(b) が一致しない — NULL の行が集計から黙って消える"
emoji: "🕳️"
type: "tech"
topics: ["sql", "sqlite", "bigquery"]
published: false
publish_queue: true
---

## はじめに

`SUM(a - b)` と `SUM(a) - SUM(b)` は、数式としては同じです。SQL では、**`b` に NULL の行が混ざると、一致しないことがあります。** `a - NULL` は NULL になり、`SUM` は NULL の行を飛ばすので、`a` の値ごと合計から消えます。

注文に手数料を付けて手取りを出す集計で、手数料がまだ届いていない行があるときに起こります。エラーは出ません。模擬データで確かめ、欠けを数字の横に出す書き方までまとめます。

SQLite 3.55.0 で実行しました。BigQuery では実行していません。金額は架空です。

## 条件

`fee_amount` の NULL は「まだ分からない」、0 は「手数料なし」とします。

| order_id | channel | sales_amount | fee_amount |
|---|---|---:|---:|
| A-1 | amazon | 10,000 | 1,000 |
| A-2 | amazon | 20,000 | 2,000 |
| A-3 | amazon | 30,000 | NULL |
| R-1 | rakuten | 15,000 | NULL |
| R-2 | rakuten | 25,000 | NULL |
| O-1 | own | 8,000 | 0 |

## 結果: 書き方で手取りが変わる

```sql
SELECT channel,
       SUM(sales_amount)                            AS sales,
       SUM(sales_amount - fee_amount)               AS net_a,
       SUM(sales_amount) - SUM(fee_amount)          AS net_b,
       SUM(sales_amount - COALESCE(fee_amount, 0))  AS net_c
FROM sales GROUP BY channel ORDER BY channel;
```

| channel | sales | net_a | net_b | net_c |
|---|---:|---:|---:|---:|
| amazon | 60,000 | **27,000** | 57,000 | 57,000 |
| own | 8,000 | 8,000 | 8,000 | 8,000 |
| rakuten | 40,000 | NULL | NULL | **40,000** |

- **net_a**: A-3 の売上3万円がまるごと消えます。手取り率が45%に見えます
- **net_b**: 売上は全件、手数料は分かっている2件だけ。手数料を引き足りない数字です
- **net_c**: 「まだ分からない」を「0円」とみなします。rakuten は手数料ゼロの販路に見えます

販路で分けずに全体を1行で出すと、差はさらに見えにくくなります。

| | sales | net_a | net_b |
|---|---:|---:|---:|
| 全体 | 108,000 | 35,000 | 105,000 |

rakuten の NULL が表に出なくなり、どちらも普通の数字に見えます。

**どの式が正しいか、ではありません。** 手数料が分からない行がある時点で、正しい手取りは計算できません。

## 直し方1: 欠けがあるグループは手取りを出さない

```sql
SELECT channel,
       SUM(sales_amount) AS sales,
       SUM(fee_amount)   AS fee_known,
       SUM(CASE WHEN fee_amount IS NULL THEN 1 ELSE 0 END) AS fee_missing,
       CASE WHEN SUM(CASE WHEN fee_amount IS NULL THEN 1 ELSE 0 END) = 0
            THEN SUM(sales_amount) - SUM(fee_amount) END AS net
FROM sales GROUP BY channel ORDER BY channel;
```

| channel | sales | fee_known | fee_missing | net |
|---|---:|---:|---:|---:|
| amazon | 60,000 | 3,000 | 1 | NULL |
| own | 8,000 | 0 | 0 | 8,000 |
| rakuten | 40,000 | NULL | 2 | NULL |

BigQuery なら `COUNTIF(fee_amount IS NULL)` と `IF(...)` で短く書けます。締めた月の数字のように、あとで変わると困る集計に向いています。

## 直し方2: 母数をそろえて、カバー率を並べる

1行でも欠けると NULL になるのは、日次の速報では厳しすぎます。その場合は、手数料が分かっている行だけで売上と手取りを出し、全体の何割かを添えます。

```sql
SELECT channel,
       SUM(CASE WHEN fee_amount IS NOT NULL THEN sales_amount END) AS sales_matched,
       SUM(sales_amount - fee_amount) AS net_matched,
       ROUND(1.0 * SUM(CASE WHEN fee_amount IS NOT NULL THEN sales_amount END)
             / SUM(sales_amount), 3) AS coverage
FROM sales GROUP BY channel ORDER BY channel;
```

| channel | sales_matched | net_matched | coverage |
|---|---:|---:|---:|
| amazon | 30,000 | 27,000 | 0.5 |
| own | 8,000 | 8,000 | 1.0 |
| rakuten | NULL | NULL | NULL |

`net_matched` は最初の `net_a` と同じ式です。**式が悪いのではなく、全件の `sales` と並べていたのが誤り**でした。同じ行から出した `sales_matched` と並べれば、手取り率は90%と読めます。ただし、届いた分の手数料率が残りにも当てはまるとは限りません。

rakuten の coverage は 0 ではなく NULL です。0 と出したいなら、分子を `COALESCE(..., 0)` で囲みます。

## もう1つの数え間違い: 明細の行に注文の合計を持たせる

同じ集計で起きやすい、逆向きの誤りです。「1行＝注文の中の1商品」の表に注文の合計を持たせると、商品の数だけ足されます。

| order_id | sku | line_amount | order_total |
|---|---|---:|---:|
| A-1 | S1 | 6,000 | 10,000 |
| A-1 | S2 | 4,000 | 10,000 |
| A-2 | S1 | 20,000 | 20,000 |

`SUM(line_amount)` は 30,000、`SUM(order_total)` は 40,000 です。NULL で減る誤りと、重複で増える誤りが同じ表にあると、打ち消し合って気づきにくくなります。

## NULL はどこから来るか

手数料が注文と別のデータで届く場合です。Amazon の SP-API では、注文を取る `searchOrders`（Orders API v2026-01-01）の明細に、販売手数料にあたる項目が見当たりません。旧版の `getOrderItems` も同様で、こちらは2027年3月27日に削除予定です。入出金側の `listTransactions` には「Financial events might not include orders from the last 48 hours.」とあります。注文に LEFT JOIN すると、直近の注文は手数料が NULL になり得ます。API は実際には呼んでいません。

## チェックリスト

- 引き算を `SUM` の中に書くときは、両方の列の NULL の件数を先に数える
- `COALESCE(x, 0)` は、NULL が「0と同じ意味」のときだけ使う
- 手取りの横に、欠けの行数かカバー率を必ず出す
- `COUNT(*)` と `COUNT(DISTINCT order_id)` を比べ、金額の列がどちらの単位かを確かめる

## 検証コード

```python
import sqlite3
con = sqlite3.connect(":memory:")
con.executescript("""
CREATE TABLE sales (order_id TEXT, channel TEXT, sales_amount INTEGER, fee_amount INTEGER);
INSERT INTO sales VALUES
 ('A-1','amazon',10000,1000), ('A-2','amazon',20000,2000), ('A-3','amazon',30000,NULL),
 ('R-1','rakuten',15000,NULL), ('R-2','rakuten',25000,NULL), ('O-1','own',8000,0);
CREATE TABLE lines (order_id TEXT, sku TEXT, line_amount INTEGER, order_total INTEGER);
INSERT INTO lines VALUES
 ('A-1','S1',6000,10000), ('A-1','S2',4000,10000), ('A-2','S1',20000,20000);
""")
for row in con.execute("""
SELECT channel, SUM(sales_amount), SUM(sales_amount - fee_amount),
       SUM(sales_amount) - SUM(fee_amount),
       SUM(sales_amount - COALESCE(fee_amount, 0))
FROM sales GROUP BY channel ORDER BY channel"""):
    print(row)
print(con.execute("SELECT SUM(line_amount), SUM(order_total) FROM lines").fetchone())
```

## 出典（2027年1月時点で確認）

- BigQuery 集計関数（SUM） https://docs.cloud.google.com/bigquery/docs/reference/standard-sql/aggregate_functions
- Amazon SP-API searchOrders https://developer-docs.amazon/sp-api/reference/searchorders
- Amazon SP-API getOrderItems（旧版） https://developer-docs.amazon/sp-api/reference/getorderitems
- Amazon SP-API の廃止予定一覧 https://developer-docs.amazon/sp-api/docs/sp-api-deprecations
- Amazon SP-API listTransactions https://developer-docs.amazon/sp-api/reference/listtransactions
