---
title: "Shopify の lineItemGroup でバンドル販売数を数える — 構成品の行ごとに quantity を足すと多重計上になる"
emoji: "🧺"
type: "tech"
topics: ["shopify", "graphql", "sql", "sqlite", "ecommerce"]
published: false
publish_queue: true
---

## はじめに

Shopify のバンドル機能（固定・カスタム）で作ったセットは、注文の中では構成品ごとの `LineItem` として保存されます。親バンドルの情報は `lineItemGroup` から参照します。

`lineItemGroup.quantity` は「そのバンドルが注文内で何個か」を表すので、構成品の行に横持ちさせて `SUM` すると、構成品の数だけ多重に数えます。この記事では、架空データを SQLite に入れて、多重計上の再現と、バンドル単位・構成品単位の2通りの正しい集計を書きます。

Shopify の API は呼んでいません。項目の意味は公式ドキュメントで確認し、応答の形は模擬データです。

## ドキュメントで確認できること

[Start building bundles](https://shopify.dev/docs/apps/build/product-merchandising/bundles/start-building) の比較表には、固定バンドル・カスタムバンドルの両方について次のように書かれています。

| 項目 | 記載 |
|---|---|
| 注文明細への保存 | Components, with reference to parent through groupings |
| 返金・返品 | Operates at the component level |
| レポート | Sales reporting at the component level |
| 価格 | weighted price algorithm で構成品に配分 |

[`LineItemGroup`](https://shopify.dev/docs/api/admin-graphql/latest/objects/LineItemGroup) の主な項目です。

| 項目 | 型 | 説明 |
|---|---|---|
| `id` | `ID!` | グループの一意なID |
| `quantity` | `Int!` | 注文内でのグループの数量 |
| `title` | `String!` | グループの名前 |
| `variantId` | `ID` | 親バリアントのID。null あり |
| `variantSku` | `String` | 親バリアントのSKU。null あり |

`LineItem.lineItemGroup` 自体も null を許す型です。バンドルではない明細は null になる前提で組みます。

## 取得するクエリ

```graphql
query BundleLines($id: ID!) {
  order(id: $id) {
    id
    lineItems(first: 100) {
      nodes {
        id
        sku
        quantity
        currentQuantity
        discountedTotalSet { shopMoney { amount currencyCode } }
        lineItemGroup { id quantity title variantId variantSku }
      }
    }
  }
}
```

`read_orders` などのスコープが要ります。明細が100を超える注文は取りこぼすので、実際には `pageInfo` でページ送りをしてください。`discountedTotalSet` は返金・取り消し分を含み、注文全体への割引を含みません。コードによる割引も、既定では含みません。割引をすべて引いた金額が必要なら、別の項目を選んでください。

## テーブルと架空データ

```sql
CREATE TABLE line_items (
  order_id      TEXT,
  line_id       TEXT PRIMARY KEY,
  sku           TEXT,
  quantity      INTEGER,  -- 返金・取り消し分を含む
  current_qty   INTEGER,  -- 返金・取り消し分を除く
  amount        INTEGER,
  group_id      TEXT,     -- lineItemGroup.id。単品は NULL
  group_qty     INTEGER,  -- lineItemGroup.quantity
  group_sku     TEXT      -- lineItemGroup.variantSku
);

INSERT INTO line_items VALUES
-- O-1: 2点セットを2個
('O-1','L1','SHAMPOO',  2,2,3600,'G1',2,'SET-2'),
('O-1','L2','TREATMENT',2,2,3600,'G1',2,'SET-2'),
-- O-2: 単品のシャンプーを1個
('O-2','L3','SHAMPOO',  1,1,2000,NULL,NULL,NULL),
-- O-3: 2点セットを1個と、単品のトリートメントを1個
('O-3','L4','SHAMPOO',  1,1,1800,'G2',1,'SET-2'),
('O-3','L5','TREATMENT',1,1,1800,'G2',1,'SET-2'),
('O-3','L6','TREATMENT',1,1,2000,NULL,NULL,NULL),
-- O-4: 2点セットを1個。トリートメントだけ返品
('O-4','L7','SHAMPOO',  1,1,1800,'G3',1,'SET-2'),
('O-4','L8','TREATMENT',1,0,1800,'G3',1,'SET-2');
```

売れたセットは、O-1 の2個、O-3 の1個、O-4 の1個で、合計4個です。

## 間違い: 明細の行のまま group_qty を足す

```sql
SELECT group_sku, SUM(group_qty) AS bundles, SUM(amount) AS amount
FROM line_items
WHERE group_id IS NOT NULL
GROUP BY group_sku;
```

```
SET-2  8  14400
```

4個のはずが8個になりました。`group_qty` は構成品の行ごとに同じ値が入るため、2点セットなら2倍、3点セットなら3倍です。金額は構成品に分かれているので、合計の14,400は正しい値です。**数量だけが膨らみ、金額は合う**ので、金額の検算では気づけません。

## バンドル単位: 先にグループで1行にする

```sql
WITH bundles AS (
  SELECT order_id, group_id, group_sku,
         MAX(group_qty) AS bundle_qty,
         SUM(amount)    AS bundle_amount
  FROM line_items
  WHERE group_id IS NOT NULL
  GROUP BY order_id, group_id, group_sku
)
SELECT group_sku, SUM(bundle_qty) AS bundles, SUM(bundle_amount) AS amount
FROM bundles
GROUP BY group_sku;
```

```
SET-2  4  14400
```

`SUM(DISTINCT group_qty)` は使えません。数量が同じ別の注文までまとめてしまうためです。上のデータでは 2・1・1 が 2・1 になり、3個と出ます。

`variantSku` は null を許すので、SKU の無いバンドルは1つの null グループにまとまります。実データでは `variantId` もキーに残しておくほうが安全です。

## 構成品単位: グループを無視して SKU で足す

構成品ごとの点数は、グループを見ずに明細を足します。`quantity` は返金・取り消し分を含む注文時の点数、`currentQuantity` はそれを除いた点数なので、両方を並べます。

```sql
SELECT sku,
       SUM(CASE WHEN group_id IS NULL     THEN quantity ELSE 0 END) AS single_qty,
       SUM(CASE WHEN group_id IS NOT NULL THEN quantity ELSE 0 END) AS in_bundle_qty,
       SUM(quantity)    AS ordered_qty,
       SUM(current_qty) AS current_qty,
       SUM(amount)   AS amount
FROM line_items
GROUP BY sku
ORDER BY sku;
```

```
SHAMPOO    1  4  5  5  9200
TREATMENT  1  4  5  4  9200
```

仕入れの見込みに使うなら、取り消し分が混ざらない `current_qty` のほうが近い数になります。ただし、出荷した数や棚に戻った数と同じとは限りません。在庫の数は在庫側の記録で確かめます。

金額の合計は 18,400（返金分を含む）で、`line_items` 全体の合計と一致します。バンドル単位の 14,400 をここに足してはいけません。同じ売上を別の切り口で見ているだけです。

## 一部だけ返品されたバンドルを見つける

返品は構成品単位なので、「セットの半分だけ返品」が起こります。返品後のバンドル数は1つに決まりません。まず該当するグループを抜き出します。

```sql
SELECT order_id, group_id, group_sku,
       SUM(quantity)    AS ordered_units,
       SUM(current_qty) AS remaining_units
FROM line_items
WHERE group_id IS NOT NULL
GROUP BY order_id, group_id, group_sku
HAVING SUM(current_qty) > 0
   AND SUM(current_qty) < SUM(quantity);
```

```
O-4  G3  SET-2  2  1
```

O-4 を「売れたセット」に残すか外すかは、集計の目的で決めます。この検査は「2個買ったセットを、丸ごと1個返品した」場合も拾うので、出てきた行は中身を見て判断します。

## 確認していないこと

- 実際の API の応答。特に、同じ構成品が2個入るバンドルで `LineItem.quantity` がどうなるか
- アプリ独自の方法で作られたバンドル。1商品として登録しているだけなら `lineItemGroup` には出ない想定です
- 分割配送や注文編集のあとの `lineItemGroup` の変化
- SQLite 以外での実行

経営側から見た「セットと中身のどちらで数えるか」の話は、運営しているサイトの[ブログ](https://logical-web.jp/blog/)で別に扱います。

## 参考（2026年12月に確認）

- [Shopify: Start building bundles](https://shopify.dev/docs/apps/build/product-merchandising/bundles/start-building)
- [Shopify: LineItemGroup](https://shopify.dev/docs/api/admin-graphql/latest/objects/LineItemGroup)
- [Shopify: LineItem](https://shopify.dev/docs/api/admin-graphql/latest/objects/LineItem)
