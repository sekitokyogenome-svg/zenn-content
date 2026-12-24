---
title: "Shopify の totalPrice を GA4 の value に渡すと税と送料が乗る — 引き算が狂う条件を検算"
emoji: "🧾"
type: "tech"
topics: ["shopify","googleanalytics","gtm","javascript"]
published: false
publish_queue: true
---

## はじめに

Shopify の `checkout_completed` で取れる `totalPrice` を、そのまま GA4 の `purchase` の `value` に渡すと、税と送料が乗ります。かといって `totalPrice - totalTax - 送料` と引くと、価格が税込で入る場合には送料の税を二重に引きます。この記事では、合計の内訳がどの恒等式で成り立つかを判別してから `value` を求め、判別できないときは値を返さないコードを書きます。

確かめたのは Node.js 上で生成した架空の注文だけです。**実ストアと実際の GA4 では検証していません。**

## GA4 の value と、Shopify 側の各フィールド

GA4 の `value` には税と送料を含めません。[GA4 のイベントリファレンス](https://developers.google.com/analytics/devguides/collection/ga4/reference/events)には次のように書かれています。

> Set value to the sum of (price * quantity) for all items in items. Don't include shipping or tax.

一方、Shopify の [GTM チュートリアル](https://help.shopify.com/en/manual/promoting-marketing/pixels/custom-pixels/gtm-tutorial)のサンプルと対応表では、`totalPrice.amount` を `value`、`totalTax.amount` を `tax`、`shippingLine.price.amount` を `shipping` に対応させています。なお、Google & YouTube アプリが送る `value` は、[割引を反映し、税と送料を抜いた値](https://developers.google.com/tag-platform/gtagjs/reference/shopify-event-parameters)です。カスタムピクセルで自前実装した場合は、定義がそろっているかを確認する必要があります。

[`checkout_completed` のリファレンス](https://shopify.dev/docs/api/web-pixels-api/standard-events/checkout_completed)にある各フィールドは次のとおりです。

| フィールド | 公式の説明・注意点 |
|---|---|
| `subtotalPrice` | The price at checkout before duties, shipping, and taxes. |
| `totalPrice` | 関税・税・割引を含む、チェックアウト内の全商品の合計 |
| `totalTax` | 商品の行と**送料の行**にかかる税の合計 |
| `discountsAmount` | 適用された割引の合計。Checkout Extensibility へ上げたストアのみ |
| `shippingLine` | null の場合がある |

`totalTax` に送料の税も含まれる点が、あとで効いてきます。なお、`totalPrice` の公式の説明文は送料に触れていません。この記事は `totalPrice` に送料が含まれる前提で書いているので、これも実際の注文で確認してください。

## 引き算が狂う条件

税抜価格のストアなら、`totalPrice - totalTax - 送料` で商品分が残ります。送料も税抜で、税はすべて `totalTax` にまとまっているからです。

税込価格のストアで、小計と送料が税込の金額で入る場合は事情が変わります。税込11,000円の商品に税込770円の送料が付くと、合計は11,770円、`totalTax` は1,070円（商品1,000円＋送料70円）です。

```
11,770 - 1,070 - 770 = 9,930円   ← 引き算の結果
11,000 - 1,000       = 10,000円  ← 正しい値
```

770円の中の70円を、`totalTax` 側でもう一度引いているため、70円少なくなります。

ここには注意点があります。「税込ストアでは小計と送料が税込で入る」というのは、**自分が試験で置いた仮定で、実ストアでは確認していません。** 公式の文言は `subtotalPrice` を税の前の価格と説明しています。導入する前に、実際の注文の値を出力して、次のどちらの恒等式が成り立つかを確かめてください。

- 税抜の形: 合計 = 小計 + 送料 + 税
- 税込の形: 合計 = 小計 + 送料

## 恒等式で判別してから計算する

コードでは、上の2つのどちらが成り立つかで税抜・税込を判別します。`subtotalPrice` は、[Shopify の changelog（2025年4月30日）](https://shopify.dev/changelog/web-pixels-api-eventdatacheckoutsubtotalpriceamount-value-change-on-the-new-thank-you-page-and-checkout-events)によると値引き後の金額です。古い挙動や想定外に備えて、値引き前の場合も試します。成り立つ解が複数あって値が食い違えば `ambiguous`、どれも合わなければ `no_match` とし、値は返しません。

```javascript
// checkout_completed の金額から、GA4 用の value（商品のみ・税抜）を求める
// shippingRate は送料にかかる税率。JPY（小数なし）を前提にする
function classify(c) {
  const total = c.totalPrice.amount;
  const sub = c.subtotalPrice.amount;
  const ship = c.shippingLine?.price?.amount ?? 0;
  const tax = c.totalTax?.amount ?? 0;
  const disc = c.discountsAmount?.amount ?? 0;
  const hits = [];
  for (const d of disc > 0 ? [0, disc] : [0]) {
    const net = sub - d;               // d=0: 小計は値引き後 / d=disc: 値引き前
    if (net + ship + tax === total) hits.push({ taxIncluded: false, net });
    if (net + ship === total) hits.push({ taxIncluded: true, net });
  }
  return { hits, ship, tax };
}

function toPurchaseValue(c, { shippingRate = 0.1 } = {}) {
  const { hits, ship, tax } = classify(c);
  const values = hits.map(h => {
    if (!h.taxIncluded) return h.net;
    const shipTax = Math.floor((ship * shippingRate) / (1 + shippingRate) + 1e-9);
    return h.net - (tax - shipTax);
  });
  const unique = [...new Set(values)];
  if (unique.length !== 1) {
    return { ok: false, reason: unique.length ? 'ambiguous' : 'no_match' };
  }
  return { ok: true, value: unique[0], tax, shipping: ship };
}
module.exports = { classify, toPurchaseValue };
```

税込の形では、`totalTax` から送料分の税を除いた残りを商品の税とみなして、小計から引きます。送料の税率は `shippingRate` で渡します。

## 架空の注文76,040件での結果

生成した注文は、次の組み合わせです。

- 商品価格: 1,000〜20,000円（10円刻み）
- 送料: 0 / 550 / 700 / 880円
- 値引き: 0 / 100 / 500円
- 商品の税率: 8% / 10%（送料は10%）
- 値引きがある注文は、小計が値引き前の場合と値引き後の場合の両方
- 税は商品と送料で別々に切り捨て

税抜ストアと税込ストアで、それぞれ76,040件です。

| | 正解 | 誤り | ambiguous | no_match |
|---|---:|---:|---:|---:|
| 税抜ストア | 76,033 | 0 | 7 | 0 |
| 税込ストア | 76,030 | 0 | 10 | 0 |

比較のため、素朴な方法も同じ注文に当てました。「一致」は正解と1円まで一致した割合、「合計比」は算出値の総和を正解の総和で割った値です。

| 方法 | 税抜: 一致 | 税抜: 合計比 | 税込: 一致 | 税込: 合計比 |
|---|---:|---:|---:|---:|
| `totalPrice` | 0.0% | 1.147 | 0.0% | 1.146 |
| `subtotalPrice` | 60.0% | 1.012 | 0.0% | 1.103 |
| `totalPrice - totalTax - 送料` | 100.0% | 1.000 | 25.0% | 0.995 |
| 小計を合計の税率で按分 | 0.0% | 0.928 | 31.6% | 1.011 |

税抜ストアの `subtotalPrice` が60%にとどまるのは、小計に値引き前の金額が入る組み合わせで外れるためです。これは現在の公式仕様とは違う挙動を、備えとして混ぜたものです。値引き後の組み合わせに限れば、税抜ストアでは `subtotalPrice` をそのまま使えます。税込ストアの引き算で一致した25%は、送料0円の注文です。合計比が1に近くても、注文単位ではずれている点に注意が必要です。

`ambiguous` になるのは、たとえば次の注文です。

```
小計 4,620 / 税 500 / 送料 880 / 値引き 500 / 合計 5,500
```

値引き額と税額がどちらも500円なので、「税抜で小計は値引き前」（value は4,120円）と「税込で小計は値引き後」（value は4,200円）の両方が成り立ちます。金額だけでは決められません。件数はあくまで今回の生成条件でのもので、実際の注文での発生率ではありません。

### 試験の限界

注文を生成する側と判定する側が、同じ仮定を共有しています。仮定が実ストアと違えば、「誤り0」は正しさの保証になりません。端数処理の違い、関税、ポイントやギフトカード、小数のある通貨は対象外です。

コードから読み取れる注意点も2つあります。`totalTax` が0で送料がある注文は、2つの式が両方成り立って値が食い違うため、`ambiguous` になります。また、値引きがあるのに `discountsAmount` が取れず、小計が値引き前で、値引き額と税額がたまたま同じだと、税込の形と誤判定します。送料がある注文では、送料の税の分だけ大きい値が `ok: true` で返ります。

## カスタムピクセルへの組み込み

カスタムピクセルでは `require` が使えないので、`module.exports` の行を外して、2つの関数をそのまま貼ります。購読側は次のような形です。GTM チュートリアルの手順で、ピクセル内に `dataLayer` の初期化と GTM の読み込みを置いてあることが前提です。

```javascript
analytics.subscribe('checkout_completed', (event) => {
  const c = event.data.checkout;
  const r = toPurchaseValue(c, { shippingRate: 0.1 });
  const ecommerce = { transaction_id: c.order?.id };

  if (r.ok) {
    Object.assign(ecommerce, {
      value: r.value,
      currency: c.currencyCode, // value を送るなら currency も必須
      tax: r.tax,
      shipping: r.shipping,
    });
  }
  // items は既存の組み立て処理をここに足す
  window.dataLayer.push({ event: 'purchase', ecommerce });

  if (!r.ok) {
    window.dataLayer.push({
      event: 'purchase_value_unresolved',
      order_id: c.order?.id,
      reason: r.reason,
    });
  }
});
```

`ok: false` のときに `totalPrice` で埋めると、定義の違う値が黙って混ざります。そこで `value` を送らず、理由を別のイベントに残します。

ただし、ここにはトレードオフがあります。`value` を欠いた注文は、売上の数字が足りなくなります。だからといって `purchase` 自体を落とすと、取引数まで欠けます。上の例では `purchase` は送り、注文IDと理由を記録して、後から注文データと突き合わせて直せる形にしています。キー名は、GTM 側の変数の設定に合わせて調整してください。

`value` の定義を税抜にするなら、`items` の `price` も同じ定義にそろえる必要があります。今回のコードは `items` の金額を扱っていません。

## 切り替えるときに残すこと

`totalPrice` を送っていた状態から切り替えると、過去データとの間に段差ができます。切替日を記録して、期間をまたぐ比較では定義が違うことを分かるようにしておきます。

GA4 と Shopify の数字が合わない原因は、`value` の定義以外にもあります。全体の切り分けは、自サイトの[ShopifyとGA4で購入数・売上が合わない原因と直し方](https://logical-web.jp/blog/shopify-ga4-ecommerce-data-mismatch-fix/)にまとめています。
