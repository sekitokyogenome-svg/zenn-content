---
title: "Shopify の checkout_completed を purchase に変換し忘れると完了が0件になる — モックで再現"
emoji: "🧪"
type: "tech"
topics: ["shopify","googleanalytics","bigquery","javascript"]
published: false
publish_queue: true
---

## はじめに

Shopify のカスタムピクセルで受け取ったイベント名をそのまま GA4 へ転送し、集計SQLでは `purchase` を数えていると、最後の段だけが0件になります。SQLはエラーにならないので、「全員が支払いの直前で離脱した」ように見えます。

この記事では、送信側と集計側のイベント名のずれを Node.js のモックと SQLite で再現し、名前の対応表と、ずれを見つける検査を書きます。**実際の Shopify ストア・GA4・BigQuery では動かしていません。** BigQuery 用のSQLも未実行です。

## ずれが起きるコード

チェックアウトの各段階は、`analytics.subscribe` で受け取れます。ループで書くと短くなりますが、ここに落とし穴があります。

```js
const EVENTS = [
  "checkout_started",
  "checkout_shipping_info_submitted",
  "payment_info_submitted",
  "checkout_completed",
];

EVENTS.forEach((name) => {
  analytics.subscribe(name, (event) => {
    const checkout = event.data.checkout;
    sendToGa4(name, { checkout_token: checkout.token }); // Shopify の名前のまま送っている
  });
});
```

`sendToGa4` は自作の送信関数です。GA4 の購入イベントは [`purchase`](https://developers.google.com/analytics/devguides/collection/ga4/reference/events) という名前なので、集計側で `event_name = 'purchase'` と書くと、`checkout_completed` で届いた行には一致しません。

## モックで再現する

架空のチェックアウトを10件用意しました。8件が配送方法まで、6件が支払い情報まで、5件が完了まで進みます。10件のうち2件は同じ人のもので、1件目は開始直後に離脱し、同じセッションでやり直した2件目で完了しています。

送られたイベントを SQLite に入れ、チェックアウト単位で到達フラグを立てて数えた結果です。

| 送り方 | 集計の単位 | 開始 | 配送 | 支払い | 完了 |
|---|---|---:|---:|---:|---:|
| 名前をそのまま送る | `checkout_token` | 10 | 8 | 6 | **0** |
| `purchase` に変換する | `checkout_token` | 10 | 8 | 6 | 5 |
| `purchase` に変換する | セッション | **9** | 8 | 6 | 5 |

送ったイベントの行数は、変換の有無にかかわらず29件で同じでした。件数だけを監視していても、このずれには気づけません。

3行目は別の問題です。セッションで数えると、やり直した2件が1件にまとまり、開始が9になります。[`checkout_started` のリファレンス](https://shopify.dev/docs/api/web-pixels-api/standard-events/checkout_started)には、Checkout Extensibility の環境では、チェックアウトに入るたびに発生すると書かれています。やり直しのたびに `token`（チェックアウトごとの識別子）が変わるなら、`token` で重複を除くほうが1回ごとの離脱を見られます。変わるかどうかは確かめていません（最後の節に書きます）。

:::details モックのコード（node send.js | python3 funnel.py で実行）
```js
// 模擬の購読: チェックアウト10件。8件が配送、6件が支払い、5件が完了。
// 1人（s1）が同じセッションで2回チェックアウトする（t1は離脱、t2は完了）。
const EVENTS = ["checkout_started","checkout_shipping_info_submitted","payment_info_submitted","checkout_completed"];
const NAME_MAP = { checkout_completed: "purchase" };
const depth = { t1:1, t2:4, t3:4, t4:4, t5:4, t6:4, t7:3, t8:2, t9:2, t10:1 };
const session = t => (t==="t1"||t==="t2") ? "s1" : "s"+t.slice(1);
function run(mapName){
  const handlers={}, out=[];
  const analytics={subscribe:(n,cb)=>{handlers[n]=cb}};
  const sendToGa4=(n,p)=>out.push({event_name:n,...p});
  EVENTS.forEach(name=>analytics.subscribe(name,event=>{
    const c=event.data.checkout;
    sendToGa4(mapName(name),{checkout_token:c.token,session:event.session});
  }));
  for(const [t,d] of Object.entries(depth)) for(let i=0;i<d;i++)
    handlers[EVENTS[i]]({session:session(t),data:{checkout:{token:t}}});
  return out;
}
console.log(JSON.stringify({raw:run(n=>n),mapped:run(n=>NAME_MAP[n]??n)}));
```

```python
import json,sqlite3,sys
d=json.load(sys.stdin)
for v,rows in d.items():
    c=sqlite3.connect(':memory:');c.execute('create table e(n,t,s)')
    c.executemany('insert into e values(?,?,?)',[(r['event_name'],r['checkout_token'],r['session']) for r in rows])
    for key in('t','s'):
        q=f'''select sum(a),sum(b),sum(p),sum(z) from(select {key},max(n='checkout_started')a,max(n='checkout_shipping_info_submitted')b,max(n='payment_info_submitted')p,max(n='purchase')z from e group by {key})'''
        print(v,key,c.execute(q).fetchone())
    print('  names',sorted({r['event_name'] for r in rows}), len(rows))
    print('  check',c.execute("select n,count(distinct t) from e group by n").fetchall())
```
:::

## 名前の対応表を1か所に置く

変換は、送信関数の手前に対応表を1つ置いて行います。

```js
const NAME_MAP = { checkout_completed: "purchase" };

EVENTS.forEach((name) => {
  analytics.subscribe(name, (event) => {
    const checkout = event.data.checkout;
    const ga4Name = NAME_MAP[name] ?? name;
    const params = { checkout_token: checkout.token };

    if (ga4Name === "purchase") {
      params.transaction_id = checkout.order?.id;
      params.currency = checkout.currencyCode;
      params.value = checkout.subtotalPrice?.amount;
      params.items = (checkout.lineItems ?? []).map((line) => ({
        item_id: line.variant?.sku || line.variant?.id,
        item_name: line.title,
        quantity: line.quantity,
        price: line.variant?.price?.amount,
      }));
    }
    sendToGa4(ga4Name, params);
  });
});
```

モックで確かめたのは、名前の変換と `checkout_token` の受け渡しだけです。`purchase` の中身は、公式のフィールド名に沿って書いた例です。税込価格のストアでは `value` に税が混ざる可能性があります。仮定を置いた検算は[別の記事](https://zenn.dev/web_benriya/articles/shopify-checkout-completed-totalprice-ga4-value)にまとめています。また、`price` は値引き前の単価になりえるため、値引きのある注文では `items` の合計と `value` が合わないことがあります。

変換しているのは購入だけです。残りの3段も GA4 の推奨イベント名に合わせるなら、`begin_checkout`・`add_shipping_info`・`add_payment_info` に変え、次のSQLの名前の一覧も同じに直してください。

すでに Google & YouTube アプリなどで `purchase` を送っている場合は、この変換を足すと購入が二重に送られるおそれがあります。先に経路を1つに絞ってください。

なお、カスタムピクセルの中で Google タグを動かす方法は、[Google のサポート対象外](https://support.google.com/tagmanager/answer/16000892?hl=en)です。標準の購入計測で足りるなら、Google & YouTube アプリが勧められています。

## 集計の前に、名前がそろっているかを見る

ファネルを組む前に、想定した名前が届いているかを数えます。期待する名前の一覧を左側に置き、届いていない名前も0件の行として出すのが要点です。

```sql
WITH expected AS (
  SELECT name
  FROM UNNEST([
    'checkout_started',
    'checkout_shipping_info_submitted',
    'payment_info_submitted',
    'purchase'
  ]) AS name
),
actual AS (
  SELECT
    event_name,
    COUNT(*) AS event_rows,
    COUNT(DISTINCT (
      SELECT ep.value.string_value
      FROM UNNEST(event_params) AS ep
      WHERE ep.key = 'checkout_token'
    )) AS checkouts
  FROM `your_project.analytics_XXXXXXXXX.events_*`
  WHERE _TABLE_SUFFIX BETWEEN '20261201' AND '20261207'
  GROUP BY event_name
)
SELECT
  e.name,
  IFNULL(a.event_rows, 0) AS event_rows,
  IFNULL(a.checkouts, 0) AS checkouts
FROM expected AS e
LEFT JOIN actual AS a ON a.event_name = e.name
ORDER BY e.name;
```

結果の読み方は次のとおりです。

- `purchase` が0行 → 名前の変換漏れか、送信自体の失敗を疑う
- `purchase` の行はあるのに `checkouts` が0 → 別の経路の `purchase` が届いているか、`checkout_token` の付け忘れを疑う
- `checkout_shipping_info_submitted` だけ0行 → [このイベントは、Checkout Extensibility が有効なチェックアウトでだけ使える](https://shopify.dev/docs/api/web-pixels-api/standard-events/checkout_shipping_info_submitted)ので、ストアの環境を確かめる

## モックで確かめていないこと

- 実際のストアで、各イベントがどの順番・頻度で発生するか
- 同意の設定や広告ブロックで、イベントが届かない割合
- GA4 側の `transaction_id` による重複の除外
- `checkout_token` をやり直しのときに Shopify が使い回すかどうか（モックでは別の値とした）

最後の点は、数え方の結論を左右します。同じ値が使い回されるなら、`checkout_token` で数えてもやり直しは1件にまとまります。テスト注文で、離脱してから入り直したときの `token` を見比べてください。

GTM を経由した `purchase` の実装手順は、自サイトの[Shopifyカスタムピクセルで購入をGA4へ送る方法](https://logical-web.jp/blog/shopify-gtm-ga4-custom-pixel-ecommerce-tracking/)にまとめています。
