---
title: "Shopify 定期購入の離脱を cycleIndex で回数別に集計する — 解約日フィールドが無い問題と Webhook での補い方"
emoji: "🔁"
type: "tech"
topics: ["shopify", "graphql", "webhook", "subscription"]
published: false
publish_queue: true
---

## はじめに

Shopify の定期購入（Subscription）で「何回目の請求サイクルのあとで契約が終わったか」の分布を出そうとすると、最初に引っかかるのが **契約オブジェクトに解約日が残らない** ことです。この記事は、その前提で集計をどう組むかの設計メモです。

先に断っておくと、ここに書くのは Admin GraphQL API の公式ドキュメントで確認できた範囲の話だけです。`cycleIndex` が 0 始まりか 1 始まりか、Webhook のペイロードの具体的な JSON、クエリの引数の細部、レート制限については確認できていません。該当する箇所は「自分の環境で確かめること」と明記します。GraphQL のクエリは概略で、そのままでは動かない前提で読んでください。

参照した公式ドキュメントは次のとおりです。

- [SubscriptionContract](https://shopify.dev/docs/api/admin-graphql/latest/objects/SubscriptionContract)
- [SubscriptionContractSubscriptionStatus](https://shopify.dev/docs/api/admin-graphql/latest/enums/SubscriptionContractSubscriptionStatus)
- [SubscriptionBillingCycle](https://shopify.dev/docs/api/admin-graphql/latest/objects/SubscriptionBillingCycle)
- [WebhookSubscriptionTopic](https://shopify.dev/docs/api/admin-graphql/latest/enums/WebhookSubscriptionTopic)

## API から取れるもの、取れないもの

`SubscriptionContract` には `createdAt`、`updatedAt`、`status`、`orders`、`originOrder`、`lastPaymentStatus`、`lastBillingAttemptErrorType`、`nextBillingDate`、`billingAttempts` などのフィールドがあります。一方で、**解約日や解約理由に当たるフィールドはありません。** `subscriptionContractCancel` というミューテーションはありますが、いつ・なぜ止めたかはオブジェクト側に記録されません。

`updatedAt` を解約日の代わりに使いたくなりますが、ドキュメント上は「契約が更新された日時」で、解約以外の更新でも動き得ます。解約後に別の更新が入れば、解約日より後の日付になり得ます。また `nextBillingDate` はドキュメント上アプリが管理する値とされており、終了の記録としては使えません。

`status` は `ACTIVE` / `PAUSED` / `CANCELLED` / `EXPIRED` / `FAILED` の5種類です。「いま終わっているか」は分かりますが、「いつ終わったか」は分かりません。

回数のほうは `SubscriptionBillingCycle` に手がかりがあります。`cycleIndex`（何番目のサイクルか）、`cycleStartAt`、`cycleEndAt`、`billingAttemptExpectedDate`、`skipped`、`status`、`billingAttempts` などです。

## 設計の骨子

### 1. 終了の種類を分けて扱う

`CANCELLED` / `EXPIRED` / `FAILED` を同じ「離脱」にまとめないことを最初に決めます。`EXPIRED` は契約があらかじめ想定していた終了で、離脱の分子に入れると率が歪みます。`FAILED` は請求の失敗による終了で、`CANCELLED` とは対処が別になります。集計では終了種別を列として持ち、分子に入れるものを後から切り替えられるようにしておくのが無難です。

### 2. 「何回目まで届いたか」は成功した請求で数える

回数は `cycleIndex` の最大値ではなく、**成功した請求の件数**で数えます。理由はスキップの扱いです。

- `skipped` はドキュメント上「そのサイクルがスキップされたか」を示すだけで、スキップ時に発送や請求がどうなるかまでは書かれていません。自分は、スキップされた回は届いていない可能性が高いものとして「届いた回」に数えない設計にしています（実際の扱いは使っているアプリで確かめてください）。届いていない回を数えると、回数がずれます。

成功の数え方は、`SUBSCRIPTION_BILLING_ATTEMPTS_SUCCESS` の Webhook を記録する方法と、契約の `orders` の件数を数える方法があります。後者は API で後から引けるので、過去分の突き合わせに使えます。`cycleIndex` は、成功した請求の件数と食い違っていないかの照合用に取っておくと役に立ちます。**0 始まりか 1 始まりかは自分の環境で確かめてから**使ってください。

### 3. 解約日は Webhook の受信時刻を自前で記録する

解約日が契約に残らない以上、記録は自分で持つしかありません。`WebhookSubscriptionTopic` には次のトピックがあります。

- `SUBSCRIPTION_CONTRACTS_CREATE` / `ACTIVATE` / `PAUSE` / `CANCEL` / `EXPIRE` / `FAIL` / `UPDATE`
- `SUBSCRIPTION_BILLING_ATTEMPTS_SUCCESS` / `FAILURE` / `CHALLENGED`
- `SUBSCRIPTION_BILLING_CYCLES_SKIP` / `UNSKIP`

`SUBSCRIPTION_CONTRACTS_CANCEL` は、契約が解約されたときに発火するトピックです。これらはいずれも `read_own_subscription_contracts` スコープが必要です。

保存するのは、契約ID・イベント種別・受信時刻の3列を追記するだけのテーブルで足ります。ペイロードの JSON の形は確認できていないので、どのキーから契約IDを取るかは、実際に受信したものを見て決めてください。受信時刻はあくまで「通知が届いた時刻」であり、操作の発生時刻とずれる可能性があります。遅延や再送があり得る前提で、冪等に書き込む設計にしておきます。

### 4. 過去分は取れないと割り切る

Webhook は過去にさかのぼって届きません。したがって **記録を始めた日以降に終了した契約だけが、終了日つきで正確に分かります。** それ以前に終わった契約は、`status` と成功した請求の件数（`orders` から再構成）までは分かりますが、日付は分かりません。

回数別の分布だけなら、日付が無くても出せます。「何回成功して終わったか」は `orders` の件数と現在の `status` で足りるからです。日付が要るのは、期間別や月別に見たいときです。目的に応じて、どこまで遡って再構成するかを決めます。

### 5. 回数別の離脱率の出し方

見たいのは、「n 回目まで届いて、そこで終わった契約数」を「n 回目まで届いた契約数」で割った条件付きの率です。契約ごとに成功した請求の件数 `billed_count` を持っておけば、次の形で出せます。テーブル名・列名は説明用の仮のもので、実在のスキーマではありません。

```sql
-- 概略。contracts: 契約ごとに billed_count（成功した請求の件数）と end_type を持つ想定
WITH n_list AS (
  SELECT n FROM UNNEST(GENERATE_ARRAY(1, 12)) AS n
)
SELECT
  n,
  COUNTIF(c.billed_count >= n) AS reached,
  COUNTIF(c.billed_count = n AND c.end_type IN ('CANCELLED', 'FAILED')) AS ended_after_n,
  SAFE_DIVIDE(
    COUNTIF(c.billed_count = n AND c.end_type IN ('CANCELLED', 'FAILED')),
    COUNTIF(c.billed_count >= n)
  ) AS ended_rate
FROM n_list
CROSS JOIN contracts AS c
GROUP BY n
ORDER BY n;
```

注意点が1つあります。まだ `ACTIVE` の契約は、「次の請求を待っているだけ」なのか「ここで終わる」のかが確定していません。直近に n 回目に達した契約を `reached` に含めると、終了がまだ起きていない分だけ率が低く出ます。n 回目に達してから1サイクル分の期間が過ぎた契約だけを対象にするなど、**観察が済んだ契約に絞る**必要があります。

## 出力の例（架空のサンプル）

以下は架空のサンプルデータによる出力例です。実在の店舗や案件の結果ではありません。計算を追いやすいように、`ACTIVE` の契約と `EXPIRED` は無いものとして単純化しています。

| n（成功した請求の件数） | n 回目まで届いた契約数 | n 回目で終わった契約数 | 離脱率 |
|---:|---:|---:|---:|
| 1 | 1,000 | 180 | 18.0% |
| 2 | 820 | 98 | 12.0% |
| 3 | 722 | 58 | 8.0% |
| 4 | 664 | 33 | 5.0% |

読み方は、各行の「届いた契約数」が、前の行の「届いた」から「終わった」を引いた数になっていることです（1,000 − 180 = 820）。分母が毎回変わる条件付きの率なので、累計の残存率とは別物です。累計を見たいなら、各回の `1 - 離脱率` を掛け合わせていきます。

## 実装するときの確認事項

ここまでを実装に落とす前に、自分の環境で確かめておきたい点を挙げます。

- `cycleIndex` の起点（0 か 1 か）
- 各 Webhook のペイロードの実際の形と、契約IDを取るキー
- 契約・請求サイクルを一括で引くときのクエリの引数と、レート制限
- 請求失敗後に再試行された場合、`BILLING_ATTEMPTS_FAILURE` と `SUCCESS` が同じサイクルに対して両方届くか
- 定期購入アプリ側（ストアに入れているアプリ）が、独自に契約を操作する場合の挙動

最後の点は、`nextBillingDate` がアプリの管理下にあることとも関わります。アプリごとにスキップや一時停止の扱いが違う場合、`skipped` や `PAUSED` の意味も変わり得ます。

## まとめ

- 契約オブジェクトに解約日は無いので、Webhook の受信時刻を自前のテーブルに記録する。`updatedAt` では代用しない
- 終了は `CANCELLED` / `EXPIRED` / `FAILED` に分け、`EXPIRED` は分子に入れない
- 「何回届いたか」は成功した請求（Webhook か `orders` の件数）で数え、`skipped` は数えない
- 記録を始めた日以降だけ日付つきで正確。それ以前は回数のみ再構成できる
- 回数別の離脱率は「n 回目で終わった数 ÷ n 回目まで届いた数」の条件付き率で出し、`ACTIVE` の未確定分を除く
