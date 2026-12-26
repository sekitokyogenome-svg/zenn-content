---
title: "Yahoo!ショッピング orderInfo の TotalPrice を分解する — UsePoint と商品券の二重計上を検算で防ぐ"
emoji: "🧩"
type: "tech"
topics: ["python", "api", "ec", "yahoo"]
published: false
publish_queue: true
---

## はじめに

Yahoo!ショッピングの注文詳細API（orderInfo）の `TotalPrice` は、モールクーポンとポイント利用を引いたあとの金額です。引く前の金額に戻そうとして項目を全部足し戻すと、商品券や特典の一部利用を二重に足すおそれがあります。`UsePoint` の説明では、特典の一部利用や商品券の利用額も加算されるとされているためです。

この記事では、どちらの足し方で `TotalPrice` が再現できるかを注文ごとに検算し、再現できない注文は値を返さないPythonを書きます。

確かめたのは**自分で作った模擬データだけ**です。実際のAPIの応答では検証していません。

## 使う項目と公式の説明

[注文詳細APIのリファレンス](https://developer.yahoo.co.jp/webapi/shopping/orderInfo.html)から、金額に関わる項目を抜き出します（2026年12月に確認）。

| 項目 | 公式の説明（要約） |
|---|---|
| `TotalPrice` | 商品金額合計（税込）＋ギフト包装料＋送料＋手数料−値引き−利用ポイント数−モールクーポン値引き額−特典の一部利用額−商品券利用額＋調整額 |
| `UsePoint` | 利用ポイント数。特典の一部利用や商品券を利用した注文では、その利用額がそれぞれ加算される |
| `GiftCardDiscount` | 利用された商品券の利用額 |
| `TotalImmediateBonusAmount` | 特典の一部利用に対するPayPayポイント利用額 |
| `TotalMallCouponDiscount` | モールクーポンで値引きされる額の合計 |
| `UnitPrice` | 商品単価。ストアクーポン利用時は値引き後 |
| `TotalCouponDiscount` | ストアクーポンの値引き合計（送料以外） |
| `ShipCharge` | 送料。送料無料クーポンの値引き後 |
| `ShippingCouponDiscount` | 送料無料クーポンによる送料の値引き額 |
| `Discount` | ストアが注文後に管理画面で入力した値引き。クーポンではない |

読み違えやすいのは2か所です。

1. `UnitPrice` と `ShipCharge` は、ストアのクーポンを引いたあとの値です。`TotalCouponDiscount` をさらに引くと二重になります。
2. `TotalPrice` の式は「利用ポイント数」「特典の一部利用額」「商品券利用額」を別々に引いています。一方で `UsePoint` は、その3つを足した値と読めます。式の「利用ポイント数」が `UsePoint` そのものを指すのかは、説明文だけでは決められませんでした。

## 2つの解釈を検算で見分ける

解釈は次の2つです。

- **inclusive**: `UsePoint` に商品券と特典が含まれている。引くのは `UsePoint` だけ
- **separate**: 含まれていない。`UsePoint`・商品券・特典をそれぞれ引く

どちらかを決め打ちにせず、`TotalPrice` と一致したほうを採用します。

```python
def n(v):
    """空欄・Noneは0として扱う(ストアクーポン未使用時は一律空欄のため)"""
    return int(v) if v not in (None, "") else 0

def decompose(o):
    """orderInfo 1注文分を、お客様の支払い・モールクーポンとポイント類・ストアの値引きに分ける"""
    goods = sum(n(i["UnitPrice"]) * n(i["Quantity"]) for i in o["Items"])
    base = (goods + n(o.get("GiftWrapCharge")) + n(o.get("ShipCharge"))
            + n(o.get("PayCharge")) - n(o.get("Discount"))
            - n(o.get("TotalMallCouponDiscount")) + n(o.get("Adjustments")))
    use, gift = n(o.get("UsePoint")), n(o.get("GiftCardDiscount"))
    bonus = n(o.get("TotalImmediateBonusAmount"))
    total = n(o["TotalPrice"])

    # inclusive: UsePointに商品券・特典が含まれる / separate: 含まれず別に引く
    credits = {"inclusive": use, "separate": use + gift + bonus}
    hits = {k: v for k, v in credits.items() if base - v == total}
    if len(set(hits.values())) != 1:
        return {"ok": False, "reason": "no_match",
                "diff": {k: total - (base - v) for k, v in credits.items()}}
    credit = next(iter(hits.values()))
    mall = n(o.get("TotalMallCouponDiscount"))
    return {
        "ok": True,
        "rule": "either" if len(hits) == 2 else next(iter(hits)),
        "customer_paid": total,
        "mall_coupon": mall,
        "point_like": credit,
        "store_discount": n(o.get("TotalCouponDiscount"))
                          + n(o.get("ShippingCouponDiscount")) + n(o.get("Discount")),
        "store_gross": total + mall + credit,
    }
```

返す値の意味は次のとおりです。

- `customer_paid`: `TotalPrice` そのもの
- `mall_coupon`: モールクーポンの値引き額
- `point_like`: ポイント・特典・商品券の利用額の合計
- `store_discount`: ストアクーポンと、ストアが入力した値引き
- `store_gross`: `TotalPrice` にモールクーポンとポイント類を足し戻した額（ストアの値引きは引いたまま）

`store_gross` を分けて持つのは、この部分がストアに支払われる側の項目だからです。[出店者向けのQ&A](https://business-ec.yahoo.co.jp/shopping/question/)では、Yahoo!ショッピングから出店者へ支払う項目に「ポイント利用分」「モールクーポン利用分」「商品券利用料」が挙がっています。「特典の一部利用」という名前の項目は、この一覧にはありません。どこに含まれるかは、精算の明細で確かめてください。

## 模擬データ512件で試す

価格・数量・ストアクーポン・モールクーポン・ポイント・商品券・特典・送料をそれぞれ2通りずつ組み合わせると256件です。これを inclusive の形と separate の形で作り、合計512件を通しました。比較のため、`UsePoint`・商品券・特典・モールクーポンをすべて足し戻す素朴な式も当てています。

| 模擬データの形 | 検算つき: 正解 | 検算つき: 誤り | 素朴な式: 正解 | 素朴な式: 誤り |
|---|---:|---:|---:|---:|
| inclusive（256件） | 256 | 0 | 64 | 192 |
| separate（256件） | 256 | 0 | 256 | 0 |

素朴な式が inclusive で正解した64件は、商品券も特典も使っていない注文です。商品券か特典がある注文では、すべて二重に足していました。件数は組み合わせの作り方で決まるもので、実際の注文での発生率ではありません。

具体例を1件示します。

```
UnitPrice 9500 / ShipCharge 600 / TotalMallCouponDiscount 500
UsePoint 1200（ポイント120 + 商品券1000 + 特典80）
TotalPrice 8400

検算つき : store_gross = 8400 + 500 + 1200 = 10100（9500 + 600 と一致）
素朴な式 : 8400 + 500 + 1200 + 1000 + 80  = 11180（1080円多い）
```

## 合わない注文は値を返さない

同じ注文の `TotalPrice` を100円ずらすと、次の結果になります。

```
{'ok': False, 'reason': 'no_match', 'diff': {'inclusive': -100, 'separate': 980}}
```

`diff` は、それぞれの解釈で計算した額との差です。`ok: False` の注文を0円や `TotalPrice` で埋めると、定義の違う金額が黙って合計に混ざります。別の表に分けて、注文IDと `diff` を残すほうが後から追えます。

## この検算の限界

- 模擬データを作る側と判定する側が、同じ式を前提にしています。前提が実際の応答と違えば「誤り0」は正しさの保証になりません。最初に、商品券を使った実際の注文を1件通してください。
- 商品券も特典も使っていない注文では、2つの解釈が同じ値になり `either` を返します。`either` ばかりのうちは、どちらの仕様かはまだ分かっていません。
- キャンセルや一部返品のあとに、各項目がどう書き換わるかは確認していません。
- LINE経由の注文にある `LineGiftCharge` は扱っていません。
- `UsePoint` は利用側の値です（説明上は商品券や特典の利用額も含みます）。購入者に付与したポイントの原資は別の話で、この計算には入りません。
- `UsePaypayPoint`（PayPayポイント利用額）は使っていません。`UsePoint` との関係は、説明からは確認できていません。
- 商品オプションの価格（`ItemOption` の `Price`）が `UnitPrice` に含まれるかも、説明からは分かりません。含まれない場合、多くは `no_match` になりますが、差額が商品券・特典の利用額と偶然同じだと見逃すおそれがあります。

## まとめ

`TotalPrice` から逆算するときは、項目の足し引きを決め打ちにせず、`TotalPrice` が再現できることを注文ごとに確かめてから使います。

モールと自社ECの売上が合わない原因は、値引きの定義以外にもあります。注文の数字と入金の数字の違いは、自サイトの[楽天とAmazonで売上の数字が合わないのは、集計ミスではないかもしれない](https://logical-web.jp/blog/rakuten-amazon-uriage-suuji-awanai/?utm_source=zenn&utm_medium=article&utm_campaign=related_article)にまとめています。

:::message
モールと自社ECの売上データの突合や、GA4・BigQuery の構築を承っています（スポット相談1万円〜）。
[ウェブの便利屋（ろじかる）](https://logical-web.jp/?utm_source=zenn&utm_medium=article&utm_campaign=footer_cta)
:::
