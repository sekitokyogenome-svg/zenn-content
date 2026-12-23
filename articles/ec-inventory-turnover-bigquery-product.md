---
title: "売上ゼロのSKUが集計から消える — LEFT JOINとCOALESCE、SAFE_DIVIDEのNULL処理をBigQueryで確認する"
emoji: "📦"
type: "tech"
topics: ["bigquery","googleanalytics","sql","ec"]
published: false
publish_queue: true
---

## はじめに

在庫回転率をSQLで出すとき、いちばん見つけたいのは「期間中に1個も売れていないSKU」です。ところが、書き方しだいでこのSKUが結果から消えます。消える場所は3つあります。

1. 売上を起点に `INNER JOIN` すると、売上の行がないSKUは出てこない
2. 回転日数に変換すると、回転率0での割り算になり `SAFE_DIVIDE` が `NULL` を返す
3. `CASE` の条件が `NULL` の比較になり、`ELSE`（多くは「健全」）に落ちる

本記事では、GA4のBigQueryエクスポートと在庫マスタを結合し、この3か所を順に塞いだクエリを組み立てます。

---

## 在庫回転率とは何か——算式と読み方

在庫回転率は一般的に以下の式で計算されます。

```text
在庫回転率 = 売上数量 ÷ 平均在庫数
（金額で見る場合は 売上原価 ÷ 平均在庫金額）
```

たとえば、ある商品の月間販売数が100個で、月初在庫が50個・月末在庫が30個であれば、平均在庫は40個です。この場合の在庫回転率は `100 ÷ 40 = 2.5` となります。つまり、その月のあいだに在庫が2.5回転したことを意味します。

ECの文脈では、GA4の購買イベント（`purchase`）から商品ごとの販売数量を取得し、倉庫管理システム（WMS）やスプレッドシートで管理している在庫数と組み合わせる形が現実的です。BigQueryにGA4データがエクスポートされていれば、SQLで商品ごとの販売数量を集計できます。

:::message
在庫回転率の目安は業種や商品カテゴリによって異なります。まずは自社商品どうしの相対比較から始めることをお勧めします。
:::

---

## GA4のBigQueryエクスポートから商品別販売数量を取得するSQL

GA4のBigQueryエクスポートでは、`events_*` テーブルに購買イベントが記録されています。商品情報は `items` 配列の中に格納されているため、`UNNEST` を使って展開する必要があります。

以下のSQLは、指定した期間内の商品別販売数量と売上金額を集計するものです。プロジェクトIDとデータセット名はご自身の環境に合わせて書き換えてください。

```sql
-- 商品別 販売数量・売上金額の集計（GA4 BigQueryエクスポート）
SELECT
  item.item_id                          AS product_id,
  item.item_name                        AS product_name,
  SUM(item.quantity)                    AS total_quantity_sold,
  ROUND(SUM(item.item_revenue), 2)      AS total_revenue
FROM
  `your_project.analytics_XXXXXXX.events_*`,
  UNNEST(items) AS item
WHERE
  _TABLE_SUFFIX BETWEEN '20250601' AND '20250630'
  AND event_name = 'purchase'
  AND item.quantity > 0
GROUP BY
  product_id,
  product_name
ORDER BY
  total_quantity_sold DESC
;
```

このSQLをベースに、BigQueryのストレージに在庫マスタを別テーブルとして持たせることで、回転率の計算まで一気通貫で行えます。

:::message
GA4の `purchase` イベントには返品や取り消しは通常含まれません。精度を上げたい場合は、ECプラットフォーム側の注文データをBigQueryに連携してGA4データと照合することも検討してください。
:::

---

## 在庫マスタと結合して回転率を算出するSQL

在庫データをBigQueryにアップロード（またはGoogle スプレッドシートと連携）した前提で、商品別の在庫回転率を算出するSQLを示します。

在庫マスタテーブルの想定スキーマは以下の通りです。

| カラム名 | 型 | 内容 |
|---|---|---|
| product_id | STRING | 商品ID |
| product_name | STRING | 商品名 |
| stock_start | INT64 | 期初在庫数 |
| stock_end | INT64 | 期末在庫数 |

```sql
-- 在庫回転率の算出（GA4販売実績 × 在庫マスタ）
WITH sales AS (
  SELECT
    item.item_id                     AS product_id,
    SUM(item.quantity)               AS total_quantity_sold
  FROM
    `your_project.analytics_XXXXXXX.events_*`,
    UNNEST(items) AS item
  WHERE
    _TABLE_SUFFIX BETWEEN '20250601' AND '20250630'
    AND event_name = 'purchase'
    AND item.quantity > 0
  GROUP BY
    product_id
),
inventory AS (
  SELECT
    product_id,
    product_name,
    stock_start,
    stock_end,
    SAFE_DIVIDE(stock_start + stock_end, 2) AS avg_stock
  FROM
    `your_project.your_dataset.inventory_master`
)
SELECT
  inv.product_id,
  inv.product_name,
  COALESCE(s.total_quantity_sold, 0)              AS total_quantity_sold,
  inv.avg_stock,
  ROUND(
    SAFE_DIVIDE(COALESCE(s.total_quantity_sold, 0), inv.avg_stock),
    2
  )                                               AS inventory_turnover_rate
FROM
  inventory AS inv
LEFT JOIN
  sales AS s
  ON inv.product_id = s.product_id
ORDER BY
  inventory_turnover_rate ASC NULLS LAST  -- 回転率の低い順（平均在庫0などの判定不能は末尾）
;
```

在庫マスタを左側に置いた `LEFT JOIN` なので、GA4に購入がないSKUも残ります。その行の `total_quantity_sold` は `NULL` になるため、`COALESCE(..., 0)` で0に直してから割っています。平均在庫が0のSKUは、`SAFE_DIVIDE` がエラーの代わりに `NULL` を返します。

これで1つ目の穴が塞がります。

---

## 回転日数に変換すると、売上ゼロのSKUがNULLになる

回転率を日数に直すと読みやすくなりますが、ここで2つ目の穴が開きます。

```text
在庫回転日数 = 期間の日数 ÷ 在庫回転率
```

売上ゼロのSKUは回転率が0なので、`SAFE_DIVIDE(30, 0)` は `NULL` です。BigQueryの `ORDER BY ... DESC` は `NULL` を最後に並べるため、「回転日数の長い順」に並べると、いちばん動いていないSKUが末尾に回ります。

3つ目の穴は `CASE` です。`NULL >= 180` の結果は `NULL` で、`CASE WHEN` では成立しない扱いになります。次のように書くと、売上ゼロのSKUが「健全」と判定されます。

```sql
-- NG: 売上ゼロのSKUが ELSE に落ちる
CASE WHEN turnover_days >= 180 THEN '滞留' ELSE '健全' END
```

対処は、販売数量を残しておいて先に判定することです。前のクエリの結果を `turnover` というCTEまたはビューにした場合、次のようになります。

```sql
-- OK: 販売数量0を先に拾い、NULLがELSEに落ちないようにする
WITH days AS (
  SELECT
    product_id,
    product_name,
    total_quantity_sold,
    avg_stock,
    SAFE_DIVIDE(30, SAFE_DIVIDE(total_quantity_sold, avg_stock)) AS turnover_days
  FROM turnover
  WHERE avg_stock > 0          -- 在庫があるSKUだけを判定する
)
SELECT
  *,
  CASE
    WHEN total_quantity_sold = 0 THEN '滞留（期間中の販売なし）'
    WHEN turnover_days >= 180    THEN '滞留'
    ELSE '健全'
  END AS stock_status
FROM days
ORDER BY turnover_days DESC NULLS FIRST
;
```

`30` は集計期間（6月1日〜30日）の日数、`180` は例として置いたしきい値です。`inventory_turnover_rate` ではなく数量から割り直しているのは、小数第2位で丸めた値を使うと、回転率の低いSKUほど日数の誤差が大きくなるためです。

:::message
GA4側の `item_id` と在庫マスタ側の `product_id` がそろっていないSKUも、`LEFT JOIN` では販売数量0になります。「販売なし」が不自然に多いときは、まずIDの対応を確認してください。GA4で取れるのは自社サイトの購入だけなので、モールでも売っている場合は受注データ側の数量を使う必要があります。
:::

---

## まとめ

- 在庫マスタを起点に `LEFT JOIN` し、売上のないSKUを残す
- 残した行の `NULL` は `COALESCE` で0に直してから割る
- 回転日数では売上ゼロが `NULL` に戻るので、`CASE` では販売数量0を先に判定する
- `ORDER BY ... DESC` では `NULLS FIRST` を付け、`NULL` を末尾に隠さない

関連記事: [ECの在庫回転率をGA4×BigQueryで商品別に可視化して死に筋を特定する](https://logical-web.jp/blog/ec-inventory-turnover-ga4-bigquery-deadstock/?utm_source=zenn&utm_medium=article&utm_campaign=related_article)

---

:::message
GA4・BigQuery・Looker Studio・AI自動化の構築や設定代行を承っています（中小EC・個人事業主向け／スポット相談1万円〜）。「自社の場合はどうすれば？」のご相談も歓迎です。
[ウェブの便利屋（ろじかる）](https://logical-web.jp/?utm_source=zenn&utm_medium=article&utm_campaign=footer_cta)
:::

ココナラからのご依頼はこちら → [GA4×BigQuery基盤構築サービス](https://coconala.com/services/1791205)
