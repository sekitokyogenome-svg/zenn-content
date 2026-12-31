---
title: "日次スナップショットの差分をLAGで取ると、消えた行の終了を見落とす — SQLiteで再現"
emoji: "📸"
type: "tech"
topics: ["sql", "sqlite", "bigquery", "shopify"]
published: false
publish_queue: true
---

## はじめに

契約や会員の一覧に「終了日」の列が無いとき、一覧を定期的に書き出して残し、前回と比べて終わった時期を求める方法があります。このとき `LAG(status)` で前回の状態と比べるだけだと、**終わった契約が一覧から消えるケースを1件も拾えません。**

模擬データ1,000契約を SQLite に入れて再現し、直し方と、求めた日付の誤差を整理します。**データは乱数で作ったもので、実際の契約の数字ではありません。** BigQuery では実行していません。

## 結果

毎週月曜に書き出した一覧を26週分作りました。うち1週は書き忘れたことにして抜いてあります。期間中に終わった契約は411件で、およそ半数は `CANCELLED` として一覧に残り、残りは一覧から行ごと消えます。

| 方法 | 見つかった終了 | 実際の終了 |
|---|---:|---:|
| `LAG(status)` で前回と比べる | 190 | 411 |
| 書き出し日の一覧と突き合わせる | 411 | 411 |

エラーは出ません。190件という数字だけを見ても、少ないことには気づけません。

## なぜ見落とすか

```sql
SELECT contract_id, prev_date AS last_active_on, snap_date AS first_ended_on
FROM s
WHERE prev_status = 'ACTIVE' AND status <> 'ACTIVE'
```

`s` は、`LAG` で前回の状態と日付を付けた CTE です（全文は末尾のコード）。`LAG` は、いまある行から1つ前の行を見る関数です。終わった契約の行が次の書き出しに無ければ、比べる側の行が存在しないので、`WHERE` に届くものがありません。

## 直し方：書き出した日の一覧を軸にする

「次に書き出した日」を契約ごとではなく全体で決め、その日に行があるかを見ます。

```sql
WITH cal AS (
  SELECT snap_date, LEAD(snap_date) OVER (ORDER BY snap_date) AS next_date
  FROM (SELECT DISTINCT snap_date FROM snapshots)
)
SELECT a.contract_id, a.snap_date AS last_active_on, cal.next_date AS first_ended_on
FROM snapshots a
JOIN cal ON cal.snap_date = a.snap_date
LEFT JOIN snapshots n
  ON n.contract_id = a.contract_id AND n.snap_date = cal.next_date
WHERE a.status = 'ACTIVE'
  AND cal.next_date IS NOT NULL
  AND (n.contract_id IS NULL OR n.status <> 'ACTIVE');
```

- **`cal.next_date IS NOT NULL` を外さない。** 外すと、最後の書き出しで有効だった契約が全部「終わった」になります
- **`snap_date + 7日` で結合しない。** 書き忘れた週があると、その前の週に有効だった契約が全部「消えた」ことになります。実際に書き出した日の一覧から次の日を取れば、間隔が空いても動きます
- **一部の行だけ欠けた書き出しは、この方法では見分けられません。** 取り込みの途中で切れたファイルが混ざると、大量の終了に見えます。先に書き出しごとの行数を並べ、急に減った日が無いかを見ます

一時停止のように、また有効に戻る状態がある場合は、同じ契約が2回以上出ることがあり、再開していま有効な契約も出ます。最新の書き出しで有効な契約は終了から外し、残りは契約ごとに `last_active_on` が最新の1件だけを残してください。停止を終了に数えたくない場合は、停止と終了も分けます。

## 分かるのは日付ではなく、期間

この方法で分かるのは「前回は有効で、今回は有効ではなかった」ことだけです。`first_ended_on` を終了日として月別に集計すると、月をまたいだ分がずれます。同じ模擬データで数えました。

| 見たこと | 件数（411件中） |
|---|---:|
| 期間の幅が7日 | 381 |
| 期間の幅が14日（書き忘れた週をまたぐ） | 30 |
| 期間が月をまたぎ、どちらの月か決められない | 86 |
| `first_ended_on` の月が、実際に終わった月と違った | 44 |

およそ1割が、隣の月に数えられています。月次の解約率を出すなら、次のどちらかにします。

- 書き出しを毎日にして、幅を1日に縮める
- 幅を縮められないなら、`last_active_on` と `first_ended_on` の両方の列を残し、月をまたぐ件数を集計に添える

片方の日付だけを残すと、後から誤差の大きさを調べられなくなります。

## Shopify の定期購入で使うときの注意

Shopify の契約（`SubscriptionContract`）には、[終了日にあたる項目が見当たりません](https://shopify.dev/docs/api/admin-graphql/latest/objects/SubscriptionContract)。公式アプリの Shopify Subscriptions には[契約のCSVを書き出す機能](https://help.shopify.com/en/manual/products/purchase-options/subscriptions/shopify-subscriptions/import-export/importing-and-exporting)があるので、この方法の材料になります。

ただし、終わった契約が書き出しに残るのか、消えるのかは、公式ページの記述だけでは確かめられませんでした。上のSQLはどちらでも動きますが、最初に1回書き出して確認してください。

また、このアプリには、請求の再試行がすべて失敗したときに[契約を解約する設定](https://help.shopify.com/en/manual/products/purchase-options/subscriptions/shopify-subscriptions/manage-subscriptions/manage-app-settings)があります。差分で見つけた「解約」を、すべて本人の意思とはみなせません。

:::details 再現に使ったコード（Python 3.13、標準ライブラリのみ）
```python
import random
import sqlite3
from datetime import date, timedelta

random.seed(20261231)
START = date(2026, 1, 5)                      # 月曜
SNAPS = [START + timedelta(days=7 * i) for i in range(26)]
LOST = SNAPS[10]                              # この週は書き出しを忘れた

con = sqlite3.connect(":memory:")
con.execute("CREATE TABLE snapshots(snap_date TEXT, contract_id TEXT, status TEXT)")
con.execute("CREATE TABLE truth(contract_id TEXT, ended_on TEXT)")
for i in range(1000):
    cid = f"c{i:04d}"
    ended = None
    if random.random() < 0.4:                 # 4割が期間中のどこかで終わる
        ended = START + timedelta(days=random.randint(1, 7 * 25))
        con.execute("INSERT INTO truth VALUES (?,?)", (cid, ended.isoformat()))
    keeps_row = random.random() < 0.5         # 終わった契約が一覧に残るか、消えるか
    for d in SNAPS:
        if d == LOST:
            continue
        if ended and d >= ended:
            if keeps_row:
                con.execute("INSERT INTO snapshots VALUES (?,?,?)", (d.isoformat(), cid, "CANCELLED"))
        else:
            con.execute("INSERT INTO snapshots VALUES (?,?,?)", (d.isoformat(), cid, "ACTIVE"))

LAG_ONLY = """
WITH s AS (
  SELECT contract_id, snap_date, status,
         LAG(status)    OVER w AS prev_status,
         LAG(snap_date) OVER w AS prev_date
  FROM snapshots WINDOW w AS (PARTITION BY contract_id ORDER BY snap_date)
)
SELECT contract_id, prev_date AS last_active_on, snap_date AS first_ended_on
FROM s WHERE prev_status = 'ACTIVE' AND status <> 'ACTIVE'
"""
CALENDAR = """
WITH cal AS (
  SELECT snap_date, LEAD(snap_date) OVER (ORDER BY snap_date) AS next_date
  FROM (SELECT DISTINCT snap_date FROM snapshots)
)
SELECT a.contract_id, a.snap_date AS last_active_on, cal.next_date AS first_ended_on
FROM snapshots a
JOIN cal ON cal.snap_date = a.snap_date
LEFT JOIN snapshots n
  ON n.contract_id = a.contract_id AND n.snap_date = cal.next_date
WHERE a.status = 'ACTIVE'
  AND cal.next_date IS NOT NULL
  AND (n.contract_id IS NULL OR n.status <> 'ACTIVE')
"""
print("実際に終わった契約:", con.execute("SELECT COUNT(*) FROM truth").fetchone()[0])
for name, q in (("LAGだけ", LAG_ONLY), ("書き出し日の一覧と突き合わせ", CALENDAR)):
    print(name, con.execute(f"""
      SELECT COUNT(*),
             SUM(t.ended_on > e.last_active_on AND t.ended_on <= e.first_ended_on),
             SUM(substr(t.ended_on,1,7) <> substr(e.first_ended_on,1,7)),
             SUM(substr(e.last_active_on,1,7) <> substr(e.first_ended_on,1,7)),
             MAX(julianday(e.first_ended_on) - julianday(e.last_active_on))
      FROM ({q}) e JOIN truth t USING (contract_id)""").fetchone())
print("幅の内訳", con.execute(f"""SELECT julianday(first_ended_on)-julianday(last_active_on) w, COUNT(*)
  FROM ({CALENDAR}) GROUP BY w""").fetchall())
```
:::

## 確かめていないこと

- BigQuery 上での実行。日付を `DATE` 型で持つ場合、月の比較は `substr` ではなく `DATE_TRUNC` などに書き換えます
- 実際の Shopify の書き出しファイルでの動作

終わり方を「自分で辞めた・決済失敗・期間満了」に分ける考え方は、自サイトの[定期購入の解約率の記事](https://logical-web.jp/blog/shopify-subscription-cancel-vs-payment-failed/)にまとめています。
