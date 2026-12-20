---
title: "Shopifyの注文が60日より前から返らない — read_all_orders と Bulk Operations で過去分を取り込む"
emoji: "🧾"
type: "tech"
topics: ["shopify", "graphql", "api"]
published: false
publish_queue: true
---

## はじめに

Shopify の Admin GraphQL API で注文を取っていて、60日より前の注文だけが返ってこない場合、まず疑うのはコードではなくアクセススコープです。`read_orders` だけでは作成から60日以内の注文しか読めず、それより古い注文を読むには `read_all_orders` も必要です。初回の過去分取り込みは Bulk Operations、日次の更新分は通常クエリ、という二段構えにすると整理しやすくなります。

この記事は、その取り込み（バックフィル）を組むときの手順と、自分が詰まりそうだと考える点のメモです。事実として書くのは公式ドキュメントに載っている内容だけで、載っていない部分は「未確認」と明記します。検証用の実測値は載せません。

参照した一次情報は次のとおりです。

- アクセススコープ: https://shopify.dev/docs/api/usage/access-scopes
- Bulk Operations（クエリ）: https://shopify.dev/docs/api/usage/bulk-operations/queries
- BulkOperation オブジェクト: https://shopify.dev/docs/api/admin-graphql/latest/objects/BulkOperation
- orders クエリ: https://shopify.dev/docs/api/admin-graphql/latest/queries/orders

## 症状: 古い注文だけが取れない

注文を全件取るつもりで書いたクエリが、60日より前の分を返さないことがあります。ドキュメントの記述は、`read_orders` / `write_orders` で読み書きできるのは作成から60日以内の注文のみ、というものです。

スコープが足りないまま古い注文を問い合わせたときに、エラーとして返るのか、結果から黙って外れるのかは、参照したページには書かれていません（未確認）。いずれにしても、直近2か月の注文だけで動作確認をしていると気づけません。

確認方法は単純です。ストア側で作成日が60日より前の注文を1件選び、その注文IDで取得できるかを試してください。取れなければ、スコープが足りていません。

## 権限の確認と追加

古い注文を読むには `read_all_orders` を、`read_orders` に加えて追加します。ドキュメント上の整理は次のとおりです。

- `read_all_orders` は単独では効かず、`read_orders` か `write_orders` と一緒に宣言する
- Dev Dashboard の merchant 組織（店舗側の組織）で作り、その組織のストアで使うアプリは、`read_all_orders` に承認が不要
- Partner 組織で作ったアプリは、Shopify の承認が必要。申請は Dev Dashboard のアプリの Settings → Access requests で「Read all orders」の Request access から行う

つまり、自社ストアに自社で入れるアプリなら自分で追加できます。Partner 組織のアプリを他社の店舗に入れる場合は、申請の審査期間が実装の前に入ります。審査にどのくらいかかるかは、参照したページには書かれていないため未確認です。

ドキュメントにあるのは、スコープはストア側で承認されてから有効になること、承認前のスコープを含めてアプリのバージョンを作ると `app_access` の検証エラーになること、merchant 組織のアプリは設定にスコープを足して新しいバージョンをリリース（または Shopify CLI で deploy）する、という手順です。再インストールが必要かどうかは書かれていません。追加後は、古い注文が取れるようになったかを前節の1件で必ず再確認してください。

## 二段構え: 初回は Bulk Operations、日次の差分は通常クエリ

過去分の一括取得には Bulk Operations、その後の日々の更新には通常のクエリを使う、という役割分担にします。

Bulk Operations は、クエリを非同期で実行させ、完了後に結果ファイルをダウンロードする仕組みです。ページネーションとレート制限を自分で管理しなくてよいので、数年分の注文のような量に向いています。一方、毎日数十件の更新を取るだけなら、通常クエリで十分です。

日次の差分は、`updated_at` で絞るのが定石です。`orders` クエリのリファレンスには `query: "updated_at:>2019-12-01"` や `updated_at:<now` といった例が載っています。前回の取得時刻より後を `>` で指定する形が基本になります（日時に `>=` を使う例はリファレンスに無いので、ここでは断定しません）。キャンセルや返金など、作成日ではなく更新日に動く変化を拾うために、`created_at` ではなく `updated_at` を軸にする、というのが設計上の理由です。

### Bulk Operation の実行と完了確認

流れは「実行 → 完了を検知 → URL から JSONL を取得」です。

- 実行: `bulkOperationRunQuery(query: """...""")`。戻り値の `bulkOperation { id status }` で実行IDを控える。クエリ内の `first` や `cursor`、`pageInfo` は指定しても無視される
- 完了の検知: 推奨は Webhook の `bulk_operations/finish`（`webhookSubscriptionCreate` で購読）。Webhook は到達が保証されないので、`bulkOperation(id:)` に実行IDを渡して `status` と `objectCount` を見るポーリングも併用する
- `currentBulkOperation` は非推奨（Deprecated）になっている。2026-01 以降は一覧取得に `bulkOperations` を使うよう案内されている
- status の値は `CREATED` / `RUNNING` / `COMPLETED` / `FAILED` / `CANCELED`。Webhook の payload では小文字（`completed` / `failed`）で届く
- 結果は `url` に JSONL ファイルのURLが入る（結果が空なら `null`）。途中まで取れて失敗した場合は `partialDataUrl` に部分データが入る。失敗の理由は `errorCode`（`ACCESS_DENIED` / `INTERNAL_SERVER_ERROR` / `TIMEOUT`）で分かる

```graphql
mutation {
  bulkOperationRunQuery(
    query: """
    {
      orders {
        edges {
          node {
            id
            createdAt
            lineItems {
              edges { node { id quantity } }
            }
          }
        }
      }
    }
    """
  ) {
    bulkOperation { id status }
    userErrors { field message }
  }
}
```

上のクエリは構造を示すスケッチで、**手元で実行して動作を確認したものではありません。** ミューテーションの形はリファレンスと一致させていますが、公式の例は products なので、orders 側の各フィールドは実装時にリファレンスで確認してください。

## JSONL の親子行の扱い

Bulk Operations の結果は JSONL（1行が1つの JSON）で、入れ子の構造は平らな行として出力されます。子の行には親を指す `__parentId` が自動で付きます。これはスキーマ上のフィールドではないので、クエリで指定することはできません。注文（親）と明細（子）が別々の行になるので、読み込み側で組み立て直す必要があります。

方針は次のとおりです。

1. 行に `__parentId` が無ければ、注文の行として扱う
2. `__parentId` があれば、その親の注文の子（明細など）として紐づける
3. 結果ファイル全体をメモリに載せず、1行ずつ読んで DB やテーブルに書く

ドキュメントによると、子の行は親の行より後に出力され、connection 内の順序は保たれます。ただし「親の直後に並ぶ」とまでは書かれていないので、親IDをキーに結合する実装にしておくほうが安全です。

また、クエリ内に取れる connection は最大5つ、ネストは2段までという制限があります。connection は `Node` を実装している必要があり、トップレベルの `node` / `nodes` は使えません。注文 → 明細 → さらにその下（たとえば明細ごとの割引）を1回で取ろうとすると、すぐ上限に当たります。その場合は、クエリを分けて取り、IDで結合する設計にしてください。

## 制限と運用上の注意

制限は、設計の段階で数字として押さえておくと手戻りが減ります。ドキュメントに書かれているのは次のとおりです。

- 同時実行: API 2026-01 以降は、1ショップにつきアプリあたり最大5本の bulk query を同時に実行できる。それ以前のバージョンでは種類ごとに1本
- 完了期限: クエリが10日以内に完了しないと failed になる
- 結果URLの有効期限: 1週間（BulkOperation のリファレンスでは、完了または失敗から7日後に失効）
- クエリ構造: connection は最大5つ、ネストは2段まで

運用では、次の点が効きます。

**結果URLは期限切れになる前にダウンロードする。** 完了を検知してすぐ取りにいく処理にし、取得したファイルは自前のストレージに保存してください。1週間後に同じURLをあてにすると、再実行になります。

**API バージョンを固定して書く。** 同時5本は 2026-01 以降の話なので、それ以前のバージョンを指定しているアプリでは1本です。年単位で期間を分けて並列に走らせる設計にするなら、使っているバージョンの確認が先です。

**失敗時は再実行できる形にする。** 10日以内に完了しなければ failed になるため、実行IDと対象期間を記録しておき、同じ範囲を再度投げられるようにしておくと復旧が楽です。書き込み側は、注文IDをキーにした上書き（冪等）にしておくと、重複を気にせず再実行できます。

## やらなくてよい場合

過去分が要らないなら、この仕組みは不要です。取り込みを始めた日以降の注文だけを使う用途（これから先の集計だけで足りる場合）は、通常クエリや Webhook の延長で済みます。

注文が数百件程度なら、Bulk Operations を組む手間より、通常クエリをページネーションで回すほうが手間が少ないこともあります。ここでいう「数百件」は目安で、ドキュメントに根拠のある閾値ではありません。

## まとめ

- 注文が60日より前から返らないのは、`read_orders` だけでは作成から60日以内しか読めないため。古い注文には `read_all_orders` が必要
- merchant 組織で作り同じ組織の店舗で使うアプリは承認不要。Partner 組織のアプリは Access requests から申請が必要
- 完了の検知は `bulk_operations/finish` の Webhook ＋ `bulkOperation(id:)` のポーリング。`currentBulkOperation` は非推奨
- 初回の過去分は Bulk Operations、日次の差分は `updated_at` で絞る通常クエリ
- JSONL は `__parentId` で親子を結合する。ネストは2段、connection は5つまで
- 同時5本は API 2026-01 以降、完了期限は10日、結果URLの有効期限は1週間

なお、この記事のコード例は実行して確認したものではありません。本番に組み込む前に、必ず上の公式ページと突き合わせてください。

経営判断の側から見た話として、モールの注文データを過去分までそろえるときに何を決めておくかは、自分のサイトの次の記事にまとめています（Amazon の注文レポートが30日ずつしか依頼できない件）。
https://logical-web.jp/blog/amazon-order-data-30day-window-start-saving/
