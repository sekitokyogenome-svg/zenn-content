---
title: "モール注文明細のSellerSKU・ItemId・SubCodeを1つの商品IDに寄せる — LEFT JOINの行増えと未対応の検出"
emoji: "🏷️"
type: "tech"
topics: ["sql", "sqlite", "ecommerce", "shopify", "dataengineering"]
published: false
publish_queue: true
---

## はじめに

Amazon、Yahoo!ショッピング、Shopify の注文明細は、商品を示す項目がそれぞれ違います。商品別に売上を足すには、モール側の識別子を自社の商品IDに読み替えるマッピング表が要ります。

結合そのものは `LEFT JOIN` 1つです。注意が要るのは次の2点です。

- マッピングに無い商品が、集計から黙って消える
- マッピングの有効期間が重なると、行が増えて売上が膨らむ

この記事では、小さな架空データを SQLite に入れ、両方を再現して検出するところまでを書きます。各モールの API は呼んでおらず、項目名は公式ドキュメントで確認したものです。

## 注文明細にある商品の識別子

| チャネル | 商品 | バリエーション | JAN |
|---|---|---|---|
| Amazon SP-API `searchOrders` | `product.asin` / `product.sellerSku` | 専用の項目は見当たらない | 項目が見当たらない |
| 同 `getOrderItems`（非推奨） | `ASIN` / `SellerSKU` | 同上 | 項目が見当たらない |
| Yahoo! 注文詳細API | `ItemId` | `SubCode`（設定されている場合のみ） | `Jan` |
| Shopify 注文CSV | `Lineitem sku` | 同左 | 今回は未確認 |

Amazon の `getOrderItems` は非推奨になっているので、新しく作るなら `searchOrders` を見てください。以下では、どちらの SKU も SellerSKU と書きます。

Yahoo! には `Jan` がありますが、商品登録API では `item_code` に付いている「必須」の印が `jan` にはありません。Amazon の明細には JAN の項目が見当たらないので、今回確認した範囲では、JAN だけを結合キーにはできません。

Shopify の SKU も、原則として必須ではなく、重複したままでも保存できます。**空文字と重複が来る前提**で組みます。

楽天の受注データの項目は、公開資料で確認できなかったため、この記事では扱いません。

## テーブルの形

識別子を `item_code` と `variant_code` の2列に寄せます。バリエーションが無いチャネルは、`NULL` ではなく空文字にします。`NULL = NULL` は真にならず、結合から漏れるためです。

```sql
CREATE TABLE order_lines (
  order_date   TEXT,
  channel      TEXT,
  order_id     TEXT,
  item_code    TEXT,     -- SellerSKU / ItemId / Lineitem sku
  variant_code TEXT,     -- SubCode。無ければ ''
  quantity     INTEGER,
  amount       INTEGER   -- 明細の金額（数量を掛けたあと）
);

CREATE TABLE product_map (
  channel        TEXT,
  item_code      TEXT,
  variant_code   TEXT,
  product_id     TEXT,     -- 自社の商品ID
  units_per_item INTEGER,  -- 1点売れたら単品何個分か
  valid_from     TEXT,     -- この日を含む
  valid_to       TEXT      -- この日を含まない
);
```

`units_per_item` は、2個セットのような売り方を単品の個数に戻すための列です。`valid_from` / `valid_to` は、同じ SKU を別の商品に使い回したときのためにあります。

このテーブルで表せるのは、1つの SKU が1種類の商品に対応する場合だけです。違う商品を詰め合わせたセットは、構成品ごとの行と、金額の按分ルールが別に要ります。

## サンプルデータ（架空）

```sql
INSERT INTO order_lines VALUES
('2026-12-01','amazon', 'A-1','AMZ-TEA-01','',        1,1200),
('2026-12-01','yahoo',  'Y-1','tea',       'tea-100g',2,2400),
('2026-12-02','shopify','S-1','TEA100',    '',        1,1200),
('2026-12-02','amazon', 'A-2','AMZ-TEA-2P','',        1,2300),
('2026-12-03','yahoo',  'Y-2','tea',       'tea-200g',1,2200), -- 対応なし
('2026-12-03','shopify','S-2','',          '',        1, 900), -- SKUが空
('2026-12-20','shopify','S-3','TEA100',    '',        1,1300); -- 使い回し後

INSERT INTO product_map VALUES
('amazon', 'AMZ-TEA-01','',        'P001',1,'2026-01-01','9999-12-31'),
('amazon', 'AMZ-TEA-2P','',        'P001',2,'2026-01-01','9999-12-31'),
('yahoo',  'tea',       'tea-100g','P001',1,'2026-01-01','9999-12-31'),
('shopify','TEA100',    '',        'P001',1,'2026-01-01','2026-12-15'),
('shopify','TEA100',    '',        'P009',1,'2026-12-10','9999-12-31');
```

最後の2行は、期間がわざと12月10日から14日まで重なるようにしてあります。

## 商品別の集計。未対応は消さずに残す

```sql
SELECT
  COALESCE(m.product_id, '(unmapped)') AS product_id,
  SUM(o.quantity * m.units_per_item)   AS units,
  SUM(o.amount)                        AS amount
FROM order_lines o
LEFT JOIN product_map m
  ON  o.channel      = m.channel
  AND o.item_code    = m.item_code
  AND o.variant_code = m.variant_code
  AND o.order_date  >= m.valid_from
  AND o.order_date  <  m.valid_to
GROUP BY 1
ORDER BY 1;
```

結果です。

```
(unmapped)  NULL  3100
P001        6     7100
P009        1     1300
```

合計は 11,500 で、`order_lines` の合計と一致します。`INNER JOIN` にすると `(unmapped)` の 3,100 が消えますが、エラーは出ません。

`(unmapped)` の `units` が `NULL` になるのは、個数の換算ができないからです。`COALESCE(..., 1)` で埋めると、セット商品を1個と数えた数字が混ざります。`NULL` のまま残すほうが安全です。

## 検査1: 未対応を金額の大きい順に出す

```sql
SELECT o.channel, o.item_code, o.variant_code,
       SUM(o.amount) AS amount, COUNT(*) AS line_count
FROM order_lines o
LEFT JOIN product_map m
  ON  o.channel      = m.channel
  AND o.item_code    = m.item_code
  AND o.variant_code = m.variant_code
  AND o.order_date  >= m.valid_from
  AND o.order_date  <  m.valid_to
WHERE m.product_id IS NULL
GROUP BY 1, 2, 3
ORDER BY amount DESC;
```

```
yahoo    tea  tea-200g  2200  1
shopify  ''   ''         900  1
```

上から順にマッピングへ足していけば、少ない作業で未対応の金額が減ります。`item_code` が空の行は、マッピングでは直せません。モール側の商品登録に戻って SKU を付けます。

## 検査2: 有効期間の重なり

ここまでの合計は一致していましたが、実は期間の重なりが隠れています。重なった期間の注文が、まだ1件も無かっただけです。12月12日の注文を1件足すと表に出ます。

```sql
INSERT INTO order_lines VALUES
('2026-12-12','shopify','S-4','TEA100','',1,1300);
```

```
order_lines の合計     12800
結合したあとの合計     14100
```

S-4 が P001 と P009 の両方に結び付き、1,300 が2回足されました。

注文を待たずに、マッピング表だけで見つけるには自己結合を使います。

```sql
SELECT a.channel, a.item_code, a.variant_code,
       a.product_id AS product_a, b.product_id AS product_b
FROM product_map a
JOIN product_map b
  ON  a.channel      = b.channel
  AND a.item_code    = b.item_code
  AND a.variant_code = b.variant_code
  AND a.valid_from   < b.valid_from
  AND b.valid_from   < a.valid_to;
```

```
shopify  TEA100  ''  P001  P009
```

開始日が同じ行どうしは、この条件では拾えません。キーと `valid_from` の組を一意にして、登録の時点で防ぎます。

```sql
CREATE UNIQUE INDEX product_map_key
ON product_map (channel, item_code, variant_code, valid_from);
```

P001 の `valid_to` を `2026-12-10` に直すと、自己結合の結果は0行になり、合計は両方とも 12,800 に戻りました。

## 検査3: 結合の前後で合計を比べる

毎回の集計に、結合前と結合後の合計を並べる検査を入れておきます。

```sql
SELECT
  (SELECT SUM(amount) FROM order_lines) AS before_join,
  (SELECT SUM(o.amount)
   FROM order_lines o
   LEFT JOIN product_map m
     ON  o.channel      = m.channel
     AND o.item_code    = m.item_code
     AND o.variant_code = m.variant_code
     AND o.order_date  >= m.valid_from
     AND o.order_date  <  m.valid_to) AS after_join;
```

`LEFT JOIN` なので行は減りません。金額がすべて正の値なら、`after_join` が大きいときは行が増えています。返品をマイナスの行で持つ場合は打ち消し合うことがあるので、`COUNT(*)` も並べて比べます。

ただし、この検査は期間の重なりを**注文が来てから**しか見つけられません。検査2と両方を回します。

## 確認していないこと

- 各モールの API の実際の応答（空文字か、項目ごと無いか）
- SKU の大文字と小文字の揺れ。Shopify の管理画面の検索は区別しませんが、上の SQL は区別します
- BigQuery など、SQLite 以外での実行。日付を `DATE` 型にする、一意制約の代わりに検査クエリを置く、といった調整が要ります

対応表に何を書き、社内の誰が更新するかという運用の話は、運営しているサイトの[ブログ](https://logical-web.jp/blog/)で別に扱います。

## 参考（2026年12月に確認）

- [Amazon SP-API: searchOrders](https://developer-docs.amazon/sp-api/reference/searchorders)
- [Amazon SP-API: getOrderItems（非推奨）](https://developer-docs.amazon/sp-api/reference/getorderitems)
- [Yahoo!ショッピング: 注文詳細API](https://developer.yahoo.co.jp/webapi/shopping/orderInfo.html)
- [Yahoo!ショッピング: 商品登録API](https://developer.yahoo.co.jp/webapi/shopping/editItem.html)
- [Shopify: 注文のCSVエクスポート](https://help.shopify.com/en/manual/fulfillment/managing-orders/exporting-orders)
- [Shopify: SKU](https://help.shopify.com/en/manual/products/details/sku)
