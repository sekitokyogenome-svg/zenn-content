---
title: "GA4 の refund イベント実装 — transaction_id の一致と items の有無を DebugView と BigQuery で検証する"
emoji: "↩️"
type: "tech"
topics: ["ga4", "googleanalytics", "gtm", "ecommerce"]
published: false
publish_queue: true
---

## この記事で扱うこと

GA4 の Eコマース計測で、purchase は実装済みなのに refund（返金）は未実装、というサイトは珍しくありません。この記事では refund イベントを送る実装と、送れているかを確かめる検証手順をまとめます。

仕様の細部は変わることがあるため、イベント名やパラメータは次の公式ドキュメントで確認してください。自分の記憶で断定しないよう、本文では公式に書かれている範囲にとどめ、慣行や自分の判断はそう明記しています。

- Eコマースの計測: https://developers.google.com/analytics/devguides/collection/ga4/ecommerce
- Measurement Protocol: https://developers.google.com/analytics/devguides/collection/protocol/ga4
- BigQuery エクスポートスキーマ: https://support.google.com/analytics/answer/7029846

## refund イベントの基本

refund は purchase と対になるイベントで、元の注文を特定するために `transaction_id` を送ります。ここが purchase と一致していないと、GA4 側で元の購入と結びつきません。

`items` はイベントリファレンス上は必須ではありませんが、商品別の返金指標を見るために、全額・一部のどちらの返金でも返金対象の商品を `items` に入れることが推奨されています（[ヘルプ](https://support.google.com/analytics/answer/12200568)）。

- 全額返金: `transaction_id` に加え、注文に含まれていた商品をすべて `items` に入れる
- 部分返金: `transaction_id` に加え、返金対象の商品と数量だけを `items` に入れる

`value` と `currency` は条件付きの必須で、`value` を送るなら `currency` も必要です（[イベントリファレンス](https://developers.google.com/analytics/devguides/collection/ga4/reference/events)）。

dataLayer 経由（GTM）で送る場合の形は次のとおりです。`ecommerce: null` を先に push しているのは、直前の ecommerce オブジェクトが混ざらないようにする GTM でよく使われる慣行で、このガイドのページに書かれているものではありません。

```js
// 全額返金（注文の全商品を items に）
dataLayer.push({ ecommerce: null }); // 直前の ecommerce をクリア（慣行）
dataLayer.push({
  event: 'refund',
  ecommerce: {
    transaction_id: 'T-10023',
    currency: 'JPY',
    value: 12800,
    items: [
      { item_id: 'SKU-001', item_name: 'サンプル商品A', quantity: 1, price: 3200 },
      { item_id: 'SKU-002', item_name: 'サンプル商品B', quantity: 1, price: 9600 }
    ]
  }
});

// 部分返金（対象商品と数量を items に）
dataLayer.push({ ecommerce: null });
dataLayer.push({
  event: 'refund',
  ecommerce: {
    transaction_id: 'T-10023',
    currency: 'JPY',
    value: 3200,
    items: [
      { item_id: 'SKU-001', item_name: 'サンプル商品A', quantity: 1, price: 3200 }
    ]
  }
});
```

gtag.js を直接使う場合は `gtag('event', 'refund', { ... })` に同じパラメータを渡します。GTM 側は、イベント名 `refund` のカスタムイベントトリガーと、Eコマースのデータを dataLayer から読む GA4 イベントタグを用意します。

## つまずきやすいのは transaction_id の一致

実装で一番ずれるのが `transaction_id` です。purchase では「注文番号」を送っているのに、返金処理の側では「決済ID」や「管理画面上の連番」を持っている、という状況はよくあります。

見るべき点は次の3つです。

1. purchase で送った値と、refund で送る値が文字列として完全に同じか（先頭ゼロ、接頭辞、大文字小文字）
2. 返金処理のシステムが、その値を持っているか。持っていなければ、注文データ側から引ける対応表が要る
3. 一度の注文に対して複数回の部分返金があっても、同じ `transaction_id` で送れるか

3番目は、集計時に二重計上しないための設計にも関わります。返金の単位をどう記録するかは、送る前に決めておくほうが安全です。

## 返金はブラウザの外で起きる

返金は、多くの場合、管理画面での操作やモールからの連絡で発生します。購入者のブラウザでページが開かれることはないので、タグを置いたページに dataLayer を push する方法は使えません。

選択肢は大きく2つです。

- 管理画面に返金完了のページがあり、運用者が開くなら、そこからタグで送る（運用者のブラウザ経由になる点に注意。内部トラフィック除外の設定にも影響を受けます）
- Measurement Protocol でサーバーから送る

Measurement Protocol で送るには `api_secret` が必要で、ウェブのストリームでは送信先のユーザーを示すクライアントの識別子（`client_id`）も渡します。必須項目は公式のリファレンスで確認してください。つまり、購入時の `client_id` を注文データと一緒に保存しておかないと、後から返金を同じユーザーに結びつけられません。ここは返金を実装する前に、購入時の保存項目を見直す必要があるポイントです。

エンドポイントやリクエストの形式、イベント送信の制限は、Measurement Protocol の公式ドキュメントで確認してください。送ったデータの検証用のエンドポイントが公式に用意されているかどうかも、あわせて確認すると安心です。

## 検証1: DebugView で見る

まず DebugView で、イベントが届いているか、パラメータが想定どおりかを確認します。

- タグ経由で送る場合は、GTM のプレビューモードで動かすと DebugView にデバイスが出ます（表示条件は [DebugView のヘルプ](https://support.google.com/analytics/answer/7201382) で確認してください）
- `refund` が現れたら、`transaction_id`、`value`、`currency`、部分返金なら `items` の中身を確認する
- 同じ `transaction_id` の purchase を過去に送っていることを、購入側のログでも確かめる

Measurement Protocol で送る場合の DebugView での表示の扱いは、公式の説明を見てください。ここは自分が実機で確認した範囲を超えるので、断定を避けます。

## 検証2: BigQuery で purchase と突合する

DebugView で見られるのは直近の少数のイベントだけです。本番で全件が結びついているかは、BigQuery エクスポートがあれば集計で確かめられます。

この集計で分かるのは「返金イベントのうち、元の purchase に結びついていないものが何件あるか」です。結びつかない返金が多ければ、`transaction_id` の不一致が起きていると判断できます。

以下は構造を示すための例です。列名は、エクスポートスキーマの公式ページで確認してください。特に `refund_value` が refund イベントでどう入るかは、自分の環境の実データで見て確かめることをおすすめします。

```sql
-- dataset 名と日付は自分の環境に置き換えてください
WITH purchases AS (
  SELECT
    ecommerce.transaction_id AS transaction_id,
    MIN(PARSE_DATE('%Y%m%d', event_date)) AS purchase_date,
    SUM(ecommerce.purchase_revenue) AS purchase_revenue
  FROM `your_project.analytics_XXXXXX.events_*`
  WHERE _TABLE_SUFFIX BETWEEN '20261101' AND '20261130'
    AND event_name = 'purchase'
  GROUP BY transaction_id
),
refunds AS (
  SELECT
    ecommerce.transaction_id AS transaction_id,
    SUM(ecommerce.refund_value) AS refund_value
  FROM `your_project.analytics_XXXXXX.events_*`
  WHERE _TABLE_SUFFIX BETWEEN '20261101' AND '20261231'
    AND event_name = 'refund'
  GROUP BY transaction_id
)
SELECT
  r.transaction_id,
  r.refund_value,
  p.purchase_revenue,
  p.transaction_id IS NULL AS no_matching_purchase
FROM refunds r
LEFT JOIN purchases p USING (transaction_id)
ORDER BY no_matching_purchase DESC, r.refund_value DESC;
```

`_TABLE_SUFFIX` で期間を絞っているのは、BigQuery の課金がスキャンしたデータ量で決まるためです。絞らずに `events_*` 全体を読むと、同じ集計でもスキャン量が大きく変わります。購入と返金は時間差があるので、返金側の期間を購入側より後ろまで広げています。

`no_matching_purchase` が true の行が、元の購入に結びつかない返金です。0件であれば一致は取れています。多い場合は、前節の3点を順に疑ってください。

## 計測が返金を拾えていても残る問題

refund を正しく送れるようになっても、レポート上の売上が実態と合うかは別の話です。標準レポートでの扱い、返金が計上される日付（返金日か購入日か）、広告管理画面側の ROAS との関係は、集計の目的ごとに考える必要があります。この点は経営判断に近いので、ここでは触れません。

## やらなくてよい場合

次のような状況では、refund の実装を急ぐ必要は薄いです。

- 返金が月に数件で、売上への影響が小さい。手元の返金一覧で月次に補正するほうが早い
- 注文番号と `client_id` を後から結びつける手段が無く、保存項目の設計から変える必要がある。実装より先に、購入データの持ち方を決める
- GA4 の売上を意思決定にほとんど使っておらず、基幹システム側の数字で足りている

返金率が高い商材や、広告費を GA4 の売上で判断している場合は、実装の価値が出やすくなります。

## 経営判断側の話

「返金が引かれていないと、ROAS がどう変わって見えるか」「実装にどれだけの手間をかけるべきか」という判断の話は、自サイトの記事に書きました（2026-12-19 公開予定のため、それより前はページが表示されません）。

https://logical-web.jp/blog/ga4-refund-not-sent-roas-overstated/
