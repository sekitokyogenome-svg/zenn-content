---
title: "前年同曜日比を364日前のJOINで出すと、祝日と元日がずれる — SQLiteで12か月検証"
emoji: "🗓️"
type: "tech"
topics: ["sql", "sqlite", "bigquery", "shopify"]
published: false
publish_queue: true
---

## はじめに

日別売上の前年比で曜日をそろえるとき、`date(d, '-364 days')` で自己結合する書き方があります。曜日は必ずそろいますが、**祝日はそろいません。** 月次で使うと、暦の影響が残る月と、もともと無かったずれが新しく出る月があります。

1日あたりの売れ方が2年間まったく変わらない模擬データで、2027年の12か月分を確かめました。**実際の店の売上ではありません。** SQLite で実行し、BigQuery では実行していません。

## 条件

- 平日は10万円、土日祝は15万円で固定（2026年・2027年とも同じ）
- 祝日は内閣府の一覧（振替休日などの「休日」を含む）
- 売れ方が同じなので、暦の影響を除けた方法なら前年比は 0.0% になる

## 結果

| 2027年の月 | 前年同月比 | 364日前と比較 | 平日／土日祝がずれた日数 | 日数で補正 |
|---|---:|---:|---:|---:|
| 1月 | +1.4% | **+1.4%** | 1 | 0.0% |
| 2月 | 0.0% | 0.0% | 4 | 0.0% |
| 3月 | -1.4% | 0.0% | 2 | 0.0% |
| 4月 | 0.0% | 0.0% | 2 | 0.0% |
| 5月 | 0.0% | 0.0% | 0 | 0.0% |
| 6月 | 0.0% | 0.0% | 0 | 0.0% |
| 7月 | +1.4% | 0.0% | 0 | 0.0% |
| 8月 | -1.4% | 0.0% | 2 | 0.0% |
| 9月 | -1.4% | **-1.4%** | 3 | 0.0% |
| 10月 | +1.4% | 0.0% | 0 | 0.0% |
| 11月 | -1.4% | 0.0% | 4 | 0.0% |
| 12月 | 0.0% | **-1.4%** | 1 | 0.0% |

「日数で補正」が全部 0.0% になるのは、平日と土日祝の2種類だけで売上が決まるデータを作ったからです。実データでは、セールや欠品などの差が残ります。

## ずれる3か所

### 1月: 元日の相手が1月2日になる

2027-01-01 の364日前は 2026-01-02（金曜の平日）です。2026年の元日は、どの日の相手にもなりません。

### 12月: 大晦日の相手が「同じ年の元日」になる

2027-12-31 の364日前は **2027-01-01** です。前年ではありません。364日は1年より短いので、平年の12月31日は同じ年の1月1日に当たります。前年側を `LIKE '2026-%'` で絞ってから INNER JOIN すると、エラーも出ずに12月31日の行だけが消えます。

### 日付が固定の祝日: 月の合計では隠れる

2月は月の合計が 0.0% ですが、日別では4日ずれています。

| 2027年 | 364日前 |
|---|---|
| 2/10（平日） | 2026-02-11（建国記念の日） |
| 2/11（建国記念の日） | 2026-02-12（平日） |
| 2/22（平日） | 2026-02-23（天皇誕生日） |
| 2/23（天皇誕生日） | 2026-02-24（平日） |

プラスとマイナスが打ち消し合うので、月次だけを見ていると気づけません。日別の前年比グラフや、前年比での異常検知に使うと、祝日と、前年の祝日に対応する日に、偽の山と谷が出ます。後者は今年の祝日の前日とは限らず、2027-09-21（相手は2026-09-22の休日）のように翌日のこともあります。成人の日のように「第2月曜」で決まる祝日は、この2年ではそろっていました。

## 直し方: 日数で補正する

前年の「平日の平均」「土日祝の平均」に、今年の日数を掛けて比較先を作ります。

```sql
WITH cur AS (
  SELECT substr(d, 6, 2) AS m, is_off, COUNT(*) AS days, SUM(sales) AS sales
  FROM daily WHERE d LIKE '2027-%' GROUP BY m, is_off
),
prev AS (
  SELECT substr(d, 6, 2) AS m, is_off, AVG(sales) AS avg_sales
  FROM daily WHERE d LIKE '2026-%' GROUP BY m, is_off
)
SELECT cur.m,
       ROUND(100.0 * SUM(cur.sales) / SUM(cur.days * prev.avg_sales) - 100, 1) AS adjusted
FROM cur LEFT JOIN prev USING (m, is_off)
GROUP BY cur.m;
```

使うときの注意は3つです。

- **売上0円の日も行として持つ。** 注文テーブルから直接集計すると、注文が無い日は行ごと消え、`AVG` が高く、`days` が少なく出ます。カレンダーの表に LEFT JOIN して0で埋めます
- **月の途中で使わない。** 前年側は月全体の平均なので、月初だけの売上と比べると、月初と月末の売れ方の差が混ざります
- **月の中で片方の区分だけ前年の行が無いと、比較先が小さくなる。** `SUM` は NULL を飛ばすので、前年比が高く出ます（月まるごと無ければ結果は NULL です）。前年側の日数も出して、そろっているかを見てください

土曜と日曜で売れ方が違うなら、`is_off` の2区分を「曜日7種類＋祝日」に増やせます。その分、曜日の区分は1か月に3〜5日ほどに減り、祝日の区分は6月のように0日の月もあります。1日だけの大口注文に平均が引っ張られやすくなります。

## Shopify の previous_year_match_day_of_week も52週前

ShopifyQL の `COMPARE TO` には `previous_year_match_day_of_week` があり、公式資料の説明は「52 weeks before the base date range」です。52週は364日なので、資料の説明どおりなら、上の1月や12月と同じ日付の対応になります。実際のストアでは確かめていません。

## 使い分け

| 用途 | 向いている方法 |
|---|---|
| 週次（月〜日）の前年比 | 364日前。祝日のある週には印を付ける |
| 月次の前年比 | 日数で補正 |
| 日別の前年比・異常検知 | 364日前に加え、`c.is_off <> p.is_off` の日を別扱いにする |

## 検証コード

Python の標準ライブラリだけで動きます（SQLite 3.55.0 で実行）。最後から2つ目の `print` で、ずれた日付の一覧が出ます。

```python
import sqlite3
from datetime import date, timedelta

HOLIDAYS = """
2026-01-01 2026-01-12 2026-02-11 2026-02-23 2026-03-20 2026-04-29
2026-05-03 2026-05-04 2026-05-05 2026-05-06 2026-07-20 2026-08-11
2026-09-21 2026-09-22 2026-09-23 2026-10-12 2026-11-03 2026-11-23
2027-01-01 2027-01-11 2027-02-11 2027-02-23 2027-03-21 2027-03-22
2027-04-29 2027-05-03 2027-05-04 2027-05-05 2027-07-19 2027-08-11
2027-09-20 2027-09-23 2027-10-11 2027-11-03 2027-11-23
""".split()

con = sqlite3.connect(":memory:")
con.execute("CREATE TABLE daily (d TEXT PRIMARY KEY, is_off INTEGER, sales INTEGER)")
d = date(2026, 1, 1)
while d <= date(2027, 12, 31):
    off = int(d.weekday() >= 5 or d.isoformat() in HOLIDAYS)
    con.execute("INSERT INTO daily VALUES (?,?,?)",
                (d.isoformat(), off, 150_000 if off else 100_000))
    d += timedelta(days=1)

SQL = """
WITH cur AS (
  SELECT substr(d, 6, 2) AS m, is_off, COUNT(*) AS days, SUM(sales) AS sales
  FROM daily WHERE d LIKE '2027-%' GROUP BY m, is_off
),
prev AS (
  SELECT substr(d, 6, 2) AS m, is_off, AVG(sales) AS avg_sales, SUM(sales) AS sales
  FROM daily WHERE d LIKE '2026-%' GROUP BY m, is_off
),
adj AS (
  SELECT cur.m, SUM(cur.sales) AS cur_sales, SUM(prev.sales) AS prev_sales,
         SUM(cur.days * prev.avg_sales) AS expected
  FROM cur LEFT JOIN prev USING (m, is_off) GROUP BY cur.m
),
d364 AS (
  SELECT substr(c.d, 6, 2) AS m, SUM(p.sales) AS prev364,
         SUM(c.is_off <> p.is_off) AS mismatched
  FROM daily c JOIN daily p ON p.d = date(c.d, '-364 days')
  WHERE c.d LIKE '2027-%' GROUP BY m
)
SELECT m,
       ROUND(100.0 * cur_sales / prev_sales - 100, 1) AS same_month,
       ROUND(100.0 * cur_sales / prev364 - 100, 1)    AS minus_364,
       mismatched,
       ROUND(100.0 * cur_sales / expected - 100, 1)   AS adjusted
FROM adj JOIN d364 USING (m) ORDER BY m
"""
for row in con.execute(SQL):
    print(row)
print(con.execute("""SELECT c.d, c.is_off, p.d, p.is_off FROM daily c JOIN daily p
 ON p.d = date(c.d,'-364 days') WHERE c.d LIKE '2027-%' AND c.is_off<>p.is_off""").fetchall())
print(con.execute("SELECT date('2027-01-01','-364 days')").fetchone(), sqlite3.sqlite_version)
```

## 出典（2027年1月時点で確認）

- 内閣府「国民の祝日」について https://www8.cao.go.jp/chosei/shukujitsu/gaiyou.html
- ShopifyQL COMPARE TO https://shopify.dev/docs/api/shopifyql/latest/syntax/compare-to
